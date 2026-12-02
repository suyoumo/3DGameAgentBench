"""Tests for PR #208 §3.2 (Enhanced Plan B), §3.3 (protocol isolation), and §3.4 (advisory warnings)."""
from __future__ import annotations

import asyncio
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.database import Base
from app.models import EvalTask, ModelRun
from app.routers.leaderboard_router import get_leaderboard
from app.services.score_statistics import (
    FORMAL_RANKING_MIN_COVERAGE,
    scene_ranking_eligibility,
    score_tracks,
)
from scripts.release_readiness import evaluate


async def _make_db(tmp_path: Path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'lb.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    return engine, async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


def _scene_metrics(
    *,
    score_lower: float,
    score_upper: float,
    weight_coverage: float,
    score_exact: bool = False,
    score_available: bool = True,
    evaluation_completed: bool = True,
    formal_ranking: bool = True,
    repeatability_verified: bool = True,
) -> dict:
    return {
        "scoring_mode": "scene_harness",
        "scoring": {
            "score_scope": "original_parent_rubrics",
            "evaluation_completed": evaluation_completed,
            "score_exact": score_exact,
            "score_available": score_available,
            "score": score_lower if score_available else None,
            "score_lower": score_lower,
            "score_upper": score_upper,
            "formal_ranking": formal_ranking,
            "repeatability_verified": repeatability_verified,
            "score_tracks": {
                "combined": {
                    "weight_coverage": weight_coverage,
                    "unknown_weight_ratio": round(1.0 - weight_coverage, 6),
                    "score_lower": score_lower,
                    "score_upper": score_upper,
                }
            },
        },
        "scene_evidence": {
            "repeatability_verified": repeatability_verified,
            "formal_ranking": formal_ranking,
            "independent_judgments": 2,
        },
    }


def test_scene_ranking_eligibility_enhanced_plan_b_threshold():
    assert FORMAL_RANKING_MIN_COVERAGE == 0.80

    # Exact score (100% coverage) -> eligible
    ok, reason, info = scene_ranking_eligibility(
        _scene_metrics(score_lower=0.75, score_upper=0.75, weight_coverage=1.0, score_exact=True)["scoring"]
    )
    assert ok is True and reason is None
    assert info["weight_coverage"] == 1.0 and info["unknown_weight_ratio"] == 0.0

    # 80% coverage (boundary) with completed UNKNOWN -> eligible under Enhanced Plan B
    ok, reason, info = scene_ranking_eligibility(
        _scene_metrics(score_lower=0.60, score_upper=0.80, weight_coverage=0.80, score_exact=False)["scoring"]
    )
    assert ok is True and reason is None
    assert info["weight_coverage"] == 0.80 and info["unknown_weight_ratio"] == 0.20

    # 79% coverage (< 80% floor) -> rejected as below_formal_coverage_threshold
    ok, reason, info = scene_ranking_eligibility(
        _scene_metrics(score_lower=0.59, score_upper=0.80, weight_coverage=0.79, score_exact=False)["scoring"]
    )
    assert ok is False and reason == "below_formal_coverage_threshold"

    # Incomplete evaluation -> rejected even with high coverage
    ok, reason, _ = scene_ranking_eligibility(
        _scene_metrics(
            score_lower=0.80, score_upper=0.90, weight_coverage=0.90, evaluation_completed=False
        )["scoring"]
    )
    assert ok is False and reason == "evaluation_incomplete"


def test_release_practical_allows_80pct_coverage_and_blocks_75pct_coverage(monkeypatch):
    def _mock_release(parents):
        tracks = score_tracks(parents)
        comb = tracks["combined"]
        monkeypatch.setattr(
            "app.services.release_artifacts.verify_release_artifacts",
            lambda *a, **k: {
                "ready": True,
                "full_task": True,
                "failed_reasons": [],
                "scope": {"kind": "task"},
                "checkpoints": [
                    {
                        "checkpoint": 1,
                        "score_exact": comb["score_exact"],
                        "score_available": comb["score_available"],
                        "score_valid": True,
                        "score": comb["score"],
                        "score_lower": comb["score_lower"],
                        "score_upper": comb["score_upper"],
                        "usable_signal": True,
                        "score_scope": "original_parent_rubrics",
                        "score_scope_complete": True,
                        "scoped_parent_scores": [],
                        "candidate": {"cases": []},
                        "score_tracks": tracks,
                    }
                ],
            },
        )
        return evaluate({"task": "T001", "final_checkpoint": 1})

    # 4 of 5 equal-weight parents decisive (80% coverage, 1 UNKNOWN) -> formal_ranking=True
    parents_80 = [
        {"criterion_id": f"C{i}", "verdict": "PASS" if i < 4 else "FAIL", "weight": 1,
         "processing_completed": True, "judgments_completed": True}
        for i in range(1, 5)
    ] + [
        {"criterion_id": "C5", "verdict": "UNKNOWN", "weight": 1,
         "processing_completed": True, "judgments_completed": True}
    ]
    rep_80 = _mock_release(parents_80)
    assert rep_80["formal_ranking"] is True
    assert rep_80["formal_ranking_reason"] is None
    assert rep_80["candidate_score"] == 0.6
    assert rep_80["candidate_score_lower"] == 0.6
    assert rep_80["candidate_score_upper"] == 0.8
    assert rep_80["candidate_weight_coverage"] == 0.8
    assert rep_80["candidate_unknown_weight_ratio"] == 0.2

    # 3 of 4 equal-weight parents decisive (75% coverage, 1 UNKNOWN) -> formal_ranking=False
    parents_75 = [
        {"criterion_id": f"C{i}", "verdict": "PASS", "weight": 1,
         "processing_completed": True, "judgments_completed": True}
        for i in range(1, 4)
    ] + [
        {"criterion_id": "C4", "verdict": "UNKNOWN", "weight": 1,
         "processing_completed": True, "judgments_completed": True}
    ]
    rep_75 = _mock_release(parents_75)
    assert rep_75["formal_ranking"] is False
    assert rep_75["formal_ranking_reason"] == "below_formal_coverage_threshold"
    assert rep_75["candidate_score"] == 0.75
    assert rep_75["candidate_weight_coverage"] == 0.75


def test_leaderboard_protocol_isolation_bounds_overlap_and_advisory_warnings(tmp_path, monkeypatch):
    import app.routers.leaderboard_router as lb_router

    admission_map = {
        "suite_blocked": "blocked",
        "suite_stale": "stale",
        "suite_pending": "pending",
        "suite_unmeasured": "not_evaluated",
        "suite_ok": "admitted",
    }
    monkeypatch.setattr(lb_router, "_admission_of", lambda sid: admission_map.get(sid, "not_evaluated"))

    async def _run():
        engine, db_factory = await _make_db(tmp_path)
        try:
            async with db_factory() as db:
                # Scene tasks across distinct admission categories (none should be hard-filtered)
                for tid, sid in (
                    ("t_scene_1", "suite_unmeasured"),
                    ("t_scene_blocked", "suite_blocked"),
                    ("t_scene_stale", "suite_stale"),
                    ("t_scene_pending", "suite_pending"),
                    ("t_legacy", "suite_ok"),
                ):
                    db.add(EvalTask(
                        id=tid, prompt="p", judge_model="j1", judge_harness="h",
                        status="completed", criteria_json=[{"id": "c1", "description": "d", "weight": 1.0}],
                        suite_id=sid, prompt_id=tid,
                    ))

                # Model A: 85% coverage on t_scene_1 ([0.70, 0.85]), exact 0.80 on t_scene_blocked,
                # exact 0.90 on t_scene_stale & t_scene_pending
                db.add(ModelRun(
                    id="r_a1", task_id="t_scene_1", model="modelA", display_name="ModelA",
                    status="completed", score=0.70,
                    metrics_json=_scene_metrics(score_lower=0.70, score_upper=0.85, weight_coverage=0.85),
                ))
                db.add(ModelRun(
                    id="r_a2", task_id="t_scene_blocked", model="modelA", display_name="ModelA",
                    status="completed", score=0.80,
                    metrics_json=_scene_metrics(
                        score_lower=0.80, score_upper=0.80, weight_coverage=1.0, score_exact=True
                    ),
                ))
                db.add(ModelRun(
                    id="r_a3", task_id="t_scene_stale", model="modelA", display_name="ModelA",
                    status="completed", score=0.90,
                    metrics_json=_scene_metrics(
                        score_lower=0.90, score_upper=0.90, weight_coverage=1.0, score_exact=True
                    ),
                ))
                db.add(ModelRun(
                    id="r_a4", task_id="t_scene_pending", model="modelA", display_name="ModelA",
                    status="completed", score=0.90,
                    metrics_json=_scene_metrics(
                        score_lower=0.90, score_upper=0.90, weight_coverage=1.0, score_exact=True
                    ),
                ))
                # Model B: 85% coverage on t_scene_1 ([0.75, 0.90]), and <80% coverage on t_scene_blocked (rejected)
                db.add(ModelRun(
                    id="r_b1", task_id="t_scene_1", model="modelB", display_name="ModelB",
                    status="completed", score=0.75,
                    metrics_json=_scene_metrics(score_lower=0.75, score_upper=0.90, weight_coverage=0.85),
                ))
                db.add(ModelRun(
                    id="r_b2", task_id="t_scene_blocked", model="modelB", display_name="ModelB",
                    status="completed", score=0.40,
                    metrics_json=_scene_metrics(score_lower=0.40, score_upper=0.70, weight_coverage=0.70),
                ))
                # Legacy run on t_legacy
                db.add(ModelRun(
                    id="r_leg", task_id="t_legacy", model="modelLegacy", display_name="ModelLegacy",
                    status="completed", score=0.95,
                    metrics_json={"scoring_mode": "legacy", "scoring": {"status": "completed", "score": 0.95}},
                ))
                await db.commit()

            # Default protocol = scene_harness: legacy model must NOT appear
            async with db_factory() as db:
                board = await get_leaderboard(db=db)

            assert board["scoring_protocol"] == "scene_harness"
            assert board["formal_ranking_min_coverage"] == FORMAL_RANKING_MIN_COVERAGE
            harness_names = {h["display_name"] for h in board["harnesses"]}
            assert "ModelLegacy" not in harness_names
            assert {"ModelA", "ModelB"} <= harness_names

            by_name = {h["display_name"]: h for h in board["harnesses"]}
            # ModelA: all 4 runs >=80% coverage -> ranked; avg lower=(0.70+0.80+0.90+0.90)/4=0.825
            assert by_name["ModelA"]["task_count"] == 4
            assert by_name["ModelA"]["below_coverage_count"] == 0
            assert by_name["ModelA"]["score_lower"] == 0.825
            assert by_name["ModelA"]["score_upper"] == 0.863
            assert by_name["ModelA"]["score_exact"] is False

            # ModelB: r_b1 ranked ([0.75, 0.90]), r_b2 rejected for <80% coverage
            assert by_name["ModelB"]["task_count"] == 1
            assert by_name["ModelB"]["below_coverage_count"] == 1
            assert abs(by_name["ModelB"]["score_lower"] - 0.75) < 1e-3
            assert abs(by_name["ModelB"]["score_upper"] - 0.90) < 1e-3

            # Pairwise on shared task t_scene_1: [0.70, 0.85] vs [0.75, 0.90] overlap!
            assert len(board["pairwise"]) == 1
            pair = board["pairwise"][0]
            assert pair["intervals_overlap"] is True
            assert pair["bounds_a"] is not None and pair["bounds_b"] is not None

            # §3.4: separate advisory warnings by category, NO hard filtering
            warnings_text = "\n".join(board["warnings"])
            for marker in ("Admission [blocked]", "Admission [stale]", "Admission [pending]", "Admission [not_evaluated"):
                assert marker in warnings_text, board["warnings"]
            assert board["admission"]["by_status"]["blocked"] == ["suite_blocked"]
            assert board["admission"]["by_status"]["stale"] == ["suite_stale"]
            assert board["admission"]["by_status"]["pending"] == ["suite_pending"]
            assert board["admission"]["by_status"]["not_evaluated"] == ["suite_unmeasured"]

            # Legacy protocol view: only legacy model appears
            async with db_factory() as db:
                legacy_board = await get_leaderboard(scoring_protocol="legacy", db=db)
            assert legacy_board["scoring_protocol"] == "legacy"
            assert {h["display_name"] for h in legacy_board["harnesses"]} == {"ModelLegacy"}

            # Diagnostic all protocol view: both appear + mixed-protocol warning present
            async with db_factory() as db:
                all_board = await get_leaderboard(scoring_protocol="all", db=db)
            assert all_board["scoring_protocol"] == "all"
            assert any("mixed-protocol" in w for w in all_board["warnings"])
            assert {"ModelA", "ModelB", "ModelLegacy"} <= {h["display_name"] for h in all_board["harnesses"]}
        finally:
            await engine.dispose()

    asyncio.run(_run())

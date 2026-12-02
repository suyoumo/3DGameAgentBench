"""Regression tests for Blind Audit Batch 2 (Scoring, Repeat Fusion, DB Round-trip & Leaderboard)."""
from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.database import Base
from app.models import EvalTask, ModelRun
from app.routers.leaderboard_router import _best_group, _item_key, _run_variant, get_leaderboard
from app.services import atomic_scene, evidence_contract, scene_repeat, score_statistics, scoring, trajectory_eval
from app.services.rubric_decomposition.schema import HumanRubric, RubricBreakdown
from probe_longhorizon.change_scoring import checkpoint_score


async def _make_db(tmp_path: Path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'b2.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    return engine, async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


def _scene_metrics(
    score: float,
    *,
    score_lower: float | None = None,
    score_upper: float | None = None,
    weight_coverage: float = 1.0,
    score_exact: bool = True,
    judge_prompt_hash: str = "per-run-unique",
    base_prompt: str = "template-v1",
    eval_code_sha: str = "e" * 64,
    reasoning_effort: str = "xhigh",
) -> dict:
    lo = score if score_lower is None else score_lower
    hi = score if score_upper is None else score_upper
    return {
        "scoring_mode": "scene_harness",
        "scoring": {
            "score_scope": "original_parent_rubrics",
            "evaluation_completed": True,
            "score_exact": score_exact,
            "score_available": True,
            "score": lo,
            "score_lower": lo,
            "score_upper": hi,
            "formal_ranking": True,
            "repeatability_verified": True,
            "score_tracks": {
                "combined": {
                    "weight_coverage": weight_coverage,
                    "unknown_weight_ratio": round(1.0 - weight_coverage, 6),
                    "score_lower": lo,
                    "score_upper": hi,
                }
            },
        },
        "scene_evidence": {
            "repeatability_verified": True,
            "formal_ranking": True,
            "independent_judgments": 2,
            "judge_prompt_hash": judge_prompt_hash,
            "base_judge_prompt_sha256": base_prompt,
            "evaluator_code_sha256": eval_code_sha,
            "reasoning_effort": reasoning_effort,
        },
    }


# ---------------------------------------------------------------------------
# P0-1: Leaderboard _run_variant does NOT shard by per-run judge_prompt_hash,
# distinguishes evaluator_code_sha256 / reasoning_effort, and re-attaches failures
# ---------------------------------------------------------------------------

def test_leaderboard_does_not_shard_on_per_run_prompt_hash_and_reattaches_failures(tmp_path):
    async def _run():
        engine, db_factory = await _make_db(tmp_path)
        try:
            async with db_factory() as db:
                # 6 shared suites for model-A and model-B with DIFFERENT per-run judge_prompt_hash
                for idx in range(6):
                    t = EvalTask(
                        id=f"t_{idx}", prompt="p", judge_model="j", judge_harness="h",
                        status="completed", suite_id=f"suite_{idx}", prompt_id="p1",
                        criteria_json=[{"id": "c1", "description": "d", "weight": 1.0}],
                    )
                    db.add(t)
                    db.add(ModelRun(
                        id=f"ra_{idx}", task_id=t.id, model="model-A", display_name="Model A",
                        status="completed", score=0.9,
                        metrics_json=_scene_metrics(0.9, judge_prompt_hash=f"unique-a-{idx}"),
                    ))
                    db.add(ModelRun(
                        id=f"rb_{idx}", task_id=t.id, model="model-B", display_name="Model B",
                        status="completed", score=0.5,
                        metrics_json=_scene_metrics(0.5, judge_prompt_hash=f"unique-b-{idx}"),
                    ))
                # 2 unshared generation failures for model-A (no scene_evidence yet)
                for idx in range(2):
                    tf = EvalTask(
                        id=f"tf_{idx}", prompt="p", judge_model="j", judge_harness="h",
                        status="failed", suite_id=f"unshared_fail_{idx}", prompt_id="p1",
                        criteria_json=[{"id": "c1", "description": "d", "weight": 1.0}],
                    )
                    db.add(tf)
                    db.add(ModelRun(
                        id=f"raf_{idx}", task_id=tf.id, model="model-A", display_name="Model A",
                        status="failed", score=None,
                        metrics_json={"scoring_mode": "scene_harness"},
                    ))
                await db.commit()

            async with db_factory() as db:
                payload = await get_leaderboard(board="all", scoring_protocol="scene_harness", db=db)
                assert len(payload["harnesses"]) == 2
                by_name = {h["display_name"].split(" [")[0]: h for h in payload["harnesses"]}
                assert by_name["Model A"]["task_count"] == 6
                assert by_name["Model A"]["failed_count"] == 2
                assert by_name["Model A"]["completion_rate"] == 0.75
                assert by_name["Model B"]["task_count"] == 6
                assert by_name["Model B"]["failed_count"] == 0
                assert payload["ranking"] is not None
                assert payload["ranking"]["shared_count"] == 6
                rows = {r["display_name"].split(" [")[0]: r for r in payload["ranking"]["rows"]}
                # Unshared failures do NOT distort paired ranking completion_rate over shared items
                assert rows["Model A"]["failed_count"] == 0
                assert rows["Model A"]["completion_rate"] == 1.0
                assert rows["Model A"]["score_lower"] == 0.9
                assert rows["Model A"]["score_upper"] == 0.9
                assert rows["Model B"]["intervals_overlap_leader"] is False
        finally:
            await engine.dispose()

    asyncio.run(_run())


def test_run_variant_separates_evaluator_code_sha256_and_reasoning_effort():
    r1 = ModelRun(
        id="r1", task_id="t1", model="m1", display_name="M1", status="completed", score=0.8,
        metrics_json={"scene_evidence": {"evaluator_code_sha256": "a" * 64, "reasoning_effort": "medium"}},
    )
    r2 = ModelRun(
        id="r2", task_id="t2", model="m1", display_name="M1", status="completed", score=0.8,
        metrics_json={"scene_evidence": {"evaluator_code_sha256": "b" * 64, "reasoning_effort": "medium"}},
    )
    r3 = ModelRun(
        id="r3", task_id="t3", model="m1", display_name="M1", status="completed", score=0.8,
        metrics_json={"scene_evidence": {"evaluator_code_sha256": "a" * 64, "reasoning_effort": "xhigh"}},
    )
    assert len({_run_variant(r)[0] for r in (r1, r2, r3)}) == 3


# ---------------------------------------------------------------------------
# P0-2: Quarantined prerequisite FAIL + missing sibling never marks completed/eligible
# ---------------------------------------------------------------------------

def test_quarantined_prerequisite_fail_does_not_mark_incomplete_parent_completed():
    criteria = [
        {"id": "c1", "description": "A", "weight": 8.0},
        {"id": "c2", "description": "B", "weight": 2.0},
    ]
    p1 = atomic_scene.parent_row(criteria[0], [
        {"id": "a1/default", "atom_id": "a1", "case_id": "default", "dimension": "gameplay",
         "category": "functional", "role": "required",
         "status": "PASS", "score_status": "PASS", "judgment_completed": True, "reasoning": "ok"},
    ])
    p2 = atomic_scene.parent_row(criteria[1], [
        {"id": "a2/default", "atom_id": "a2", "case_id": "default", "dimension": "gameplay",
         "category": "functional", "role": "required",
         "status": "FAIL", "score_status": "UNKNOWN", "judgment_completed": True,
         "unknown_reason": "prerequisite_failed", "reasoning": "prereq failed"},
        {"id": "a3/default", "atom_id": "a3", "case_id": "default", "dimension": "gameplay",
         "category": "functional", "role": "required",
         "status": "UNKNOWN", "score_status": "UNKNOWN", "judgment_completed": False,
         "unknown_reason": "missing_judgment", "reasoning": "missing"},
    ])
    assert p2["evidence_type"] == "undiscover"
    assert p2["decided_by_required_failure"] is False
    assert p2["judgments_completed"] is False

    outcome, _ = scoring.score_run(criteria, [p1, p2])
    assert outcome.evaluation_completed is False
    assert outcome.score_available is False
    eligible, reason, _ = score_statistics.scene_ranking_eligibility(outcome.as_metrics())
    assert eligible is False
    assert reason == "evaluation_incomplete"

    # Even if a crafted row falsely sets decided_by_required_failure=True on evidence_type='undiscover',
    # scoring.py must still refuse to mark it completed.
    crafted_p2 = {**p2, "decided_by_required_failure": True}
    outcome2, _ = scoring.score_run(criteria, [p1, crafted_p2])
    assert outcome2.evaluation_completed is False


# ---------------------------------------------------------------------------
# P0-3: Segmented case non-first segment host_validation_rejected isolation
# ---------------------------------------------------------------------------

def test_scene_repeat_isolates_host_validation_rejected_on_non_first_segment(monkeypatch):
    plan = SimpleNamespace(scenarios=[
        SimpleNamespace(
            id="sc1",
            atomic_checks=[SimpleNamespace(atom_id="a1", case_id="default", segment=1)],
        ),
        SimpleNamespace(
            id="sc2",
            atomic_checks=[SimpleNamespace(atom_id="a1", case_id="default", segment=2)],
        ),
    ])
    verdict_slot = {
        "valid": True,
        "issues": [],
        "scenarios": [
            {
                "id": "sc1",
                "checks": [{"atom_id": "a1", "case_id": "default", "status": "FAIL",
                            "reasoning": "seg1 fail", "evidence_refs": [{"kind": "state", "event_index": 0}]}],
            },
            {
                "id": "sc2",
                "checks": [{"atom_id": "a1", "case_id": "default", "status": "PASS",
                            "reasoning": "hallucinated", "evidence_refs": [{"kind": "state", "event_index": 999}]}],
            },
        ],
    }

    def fake_aggregate(p, v, cr, sp, rt, wk, **kw):
        # Simulate aggregate_atomic isolating sc2's out-of-range ref while keeping sc1 FAIL
        sc1_chk = next(c for s in v["scenarios"] if s["id"] == "sc1" for c in s["checks"])
        sc2_chk = next(c for s in v["scenarios"] if s["id"] == "sc2" for c in s["checks"])
        sc2_invalid = any(r.get("event_index", 0) > 10 for r in (sc2_chk.get("evidence_refs") or []))
        sc2_seg = {
            "scenario_id": "sc2",
            "verdict": "UNKNOWN" if sc2_invalid else sc2_chk["status"],
            "judgment_completed": not sc2_invalid and sc2_chk.get("judgment_completed") is not False,
            "unknown_reason": "host_validation_rejected" if sc2_invalid else sc2_chk.get("unknown_reason"),
            "reasoning": "rejected" if sc2_invalid else sc2_chk.get("reasoning", ""),
        }
        return [{
            "criterion_id": "c1",
            "passed": False,
            "evidence_type": "scene_harness",
            "scene_status": "FAIL",
            "diagnostics": [{
                "id": "a1/default",
                "scenario_id": "sc1",
                "atom_id": "a1",
                "case_id": "default",
                "status": "FAIL" if sc1_chk["status"] == "FAIL" else sc2_seg["verdict"],
                "judgment_completed": sc2_seg["judgment_completed"],
                "unknown_reason": None if sc1_chk["status"] == "FAIL" else sc2_seg["unknown_reason"],
                "segments": [
                    {"scenario_id": "sc1", "verdict": sc1_chk["status"],
                     "judgment_completed": sc1_chk.get("judgment_completed") is not False,
                     "unknown_reason": sc1_chk.get("unknown_reason")},
                    sc2_seg,
                ],
            }],
        }]

    monkeypatch.setattr(atomic_scene, "aggregate_atomic", fake_aggregate)
    results, merged, repeat_summary = scene_repeat.fusion_repeat_judgments(
        plan,
        [verdict_slot, verdict_slot],
        [{"id": "c1", "description": "C1"}],
        {"detailed_rubrics": {"rubrics": []}},
        [],
        Path("."),
    )
    sc2_merged = next(c for s in merged["scenarios"] if s["id"] == "sc2" for c in s["checks"])
    assert sc2_merged["status"] == "UNKNOWN"
    assert sc2_merged["evidence_refs"] == []
    diag = results[0]["diagnostics"][0]
    assert diag["judgment_completed"] is False
    assert repeat_summary["all_state_agreement"] is False
    assert scene_repeat.repeatability_verified(repeat_summary) is False


# ---------------------------------------------------------------------------
# P0-4: trajectory_eval._judgments_completed reads row["fusion"] after DB round-trip
# ---------------------------------------------------------------------------

def test_trajectory_eval_judgments_completed_reads_fusion_ledger_consistently():
    # Case A: unmeasurable non-atomic DB row with incomplete fusion ledger MUST NOT return True
    db_incomplete = {
        "criterion_id": "C1",
        "passed": True,
        "evidence_type": "scene_harness",
        "fusion": {
            "scene_status": "PASS",
            "required_case_count": 2,
            "completed_case_count": 1,
            "missing_case_ids": ["s2"],
            "judgments_completed": False,
            "diagnostics": [],
        },
    }
    assert trajectory_eval._judgments_completed(db_incomplete, "PASS") is False

    # Case B: settled atomic FAIL with decided_by_required_failure in fusion stays True
    db_settled_fail = {
        "criterion_id": "C2",
        "passed": False,
        "evidence_type": "scene_harness",
        "fusion": {
            "scene_status": "FAIL",
            "required_case_count": 2,
            "completed_case_count": 1,
            "missing_case_ids": ["a2/default"],
            "judgments_completed": False,
            "decided_by_required_failure": True,
            "unresolved_requirement_count": 0,
            "diagnostics": [
                {"atom_id": "a1", "case_id": "default", "status": "FAIL", "judgment_completed": True},
                {"atom_id": "a2", "case_id": "default", "status": "UNKNOWN", "judgment_completed": False},
            ],
        },
    }
    assert trajectory_eval._judgments_completed(db_settled_fail, "FAIL") is True


# ---------------------------------------------------------------------------
# P1-1 / P1-4 / P1-5 / P1-6 / P2 checks
# ---------------------------------------------------------------------------

def test_leaderboard_rejects_contradictory_run_score_and_dedupes_repeats(tmp_path):
    async def _run():
        engine, db_factory = await _make_db(tmp_path)
        try:
            async with db_factory() as db:
                # Contradictory run.score=0.99 vs [0.2, 0.4] must NOT be admitted
                t_bad = EvalTask(
                    id="t_bad", prompt="p", judge_model="j", judge_harness="h",
                    status="completed", suite_id="suite_bad", prompt_id="p1",
                    criteria_json=[{"id": "c1", "description": "d", "weight": 1.0}],
                )
                db.add(t_bad)
                db.add(ModelRun(
                    id="r_bad", task_id=t_bad.id, model="bad-m", display_name="Bad M",
                    status="completed", score=0.99,
                    metrics_json=_scene_metrics(0.99, score_lower=0.2, score_upper=0.4,
                                                weight_coverage=0.8, score_exact=False),
                ))
                # Repeat-inflation check: 5 repeats of easy item (1.0) + 1 hard item (0.0) -> mean 0.5, task_count 2
                for idx in range(5):
                    te = EvalTask(
                        id=f"te_{idx}", prompt="p", judge_model="j", judge_harness="h",
                        status="completed", suite_id="easy_suite", prompt_id="p1",
                        criteria_json=[{"id": "c1", "description": "easy", "weight": 1.0}],
                    )
                    db.add(te)
                    db.add(ModelRun(
                        id=f"re_{idx}", task_id=te.id, model="rep-m", display_name="Rep M",
                        status="completed", score=1.0,
                        metrics_json=_scene_metrics(1.0, judge_prompt_hash=f"h-{idx}"),
                    ))
                th = EvalTask(
                    id="th_0", prompt="p", judge_model="j", judge_harness="h",
                    status="completed", suite_id="hard_suite", prompt_id="p1",
                    criteria_json=[{"id": "c1", "description": "hard", "weight": 1.0}],
                )
                db.add(th)
                db.add(ModelRun(
                    id="rh_0", task_id=th.id, model="rep-m", display_name="Rep M",
                    status="completed", score=0.0,
                    metrics_json=_scene_metrics(0.0, judge_prompt_hash="h-hard"),
                ))
                await db.commit()

            async with db_factory() as db:
                payload = await get_leaderboard(board="all", scoring_protocol="scene_harness", db=db)
                by_name = {h["display_name"].split(" [")[0]: h for h in payload["harnesses"]}
                assert by_name["Bad M"]["avg_score"] is None
                assert by_name["Bad M"]["unjudged_count"] == 1
                assert by_name["Rep M"]["task_count"] == 2
                assert by_name["Rep M"]["avg_score"] == 0.5
        finally:
            await engine.dispose()

    asyncio.run(_run())


def test_scene_ranking_eligibility_rejects_contradictory_exact_and_score_tracks_guards_pass():
    ok, reason, _ = score_statistics.scene_ranking_eligibility({
        "score_scope": "original_parent_rubrics",
        "evaluation_completed": True,
        "score_exact": True,
        "score_available": False,
        "score_lower": 0.2,
        "score_upper": 0.9,
        "score_tracks": {"combined": {"weight_coverage": 0.3}},
    })
    assert ok is False and reason == "score_unavailable"

    ok2, reason2, _ = score_statistics.scene_ranking_eligibility({
        "score_scope": "original_parent_rubrics",
        "evaluation_completed": True,
        "score_exact": True,
        "score_available": True,
        "score_lower": 0.2,
        "score_upper": 0.9,
        "score_tracks": {"combined": {"weight_coverage": 0.3}},
    })
    assert ok2 is False and reason2 == "inconsistent_exact_score"

    tracks = score_statistics.score_tracks([{
        "criterion_id": "C1", "weight": 1.0, "rubric_track": "public",
        "verdict": "PASS", "processing_completed": True,
        "judgments_completed": False, "score_eligible": False,
    }])
    assert tracks["combined"]["score_exact"] is False
    assert tracks["combined"]["score_available"] is False


def test_evidence_contract_whitelists_host_events_and_enforces_parent_child_parity():
    base_contract = {
        "contract_version": evidence_contract.CONTRACT_VERSION,
        "protocol_version": evidence_contract.PROTOCOL_VERSION,
        "evaluation_mode": "scene",
        "evidence_method": "native_scene",
        "evidence_protocol": "scene_harness/native_scene-v1",
        "judge_harness": "h",
        "judge_model": "m",
        "reasoning_effort": "xhigh",
        "spec_sha256": "a" * 64,
        "source_sha256": "b" * 64,
        "plan_sha256": "c" * 64,
        "runtime_sha256": "d" * 64,
        "evidence_refs": [{"kind": "event", "record": "lean-assertion-trace"}],
        "observed_verdict": "PASS",
        "execution_status": "completed",
        "coverage": 1.0,
        "admission_status": "accepted",
        "unknown_reason": None,
        "evaluator_code_sha256": "e" * 64,
        "reviewed_at": "2026-12-02T00:00:00+00:00",
        "dimension": "gameplay",
        "required_evidence": ["event"],
        "common_evidence": ["event"],
        "alternative_evidence": [],
        "selected_evidence_route": None,
    }
    with pytest.raises(ValueError, match="invalid host evidence record"):
        evidence_contract.validate_evidence_contract(
            base_contract, expected_protocol=evidence_contract.PROTOCOL_VERSION
        )

    valid_unknown = {
        **base_contract,
        "evidence_refs": [{"kind": "event", "record": "navigation"}],
        "observed_verdict": "UNKNOWN",
        "execution_status": "not_executed",
        "coverage": 0.0,
        "admission_status": "diagnostic",
        "unknown_reason": "missing_judgment",
    }
    row = {
        "criterion_id": "C1",
        "passed": True,
        "evidence_type": "scene_harness",
        "diagnostics": [{"atom_id": "a1", "evidence_contract": valid_unknown}],
    }
    with pytest.raises(ValueError, match="scene_harness PASS requires all child contracts"):
        evidence_contract.enforce_score_admission([row])


def test_change_scoring_guards_unverified_new_reg_dedupes_and_excludes_undiscover():
    # All new_ids not_evaluated -> score must be None (no silent renormalization to 1.0)
    rows = [
        {"criterion_id": "n1", "passed": False, "evidence_type": "not_evaluated"},
        {"criterion_id": "r1", "passed": True, "evidence_type": "agent_judgment"},
    ]
    sc = checkpoint_score(rows, ["n1"], ["r1"], [])
    assert sc["new"] is None and sc["reg"] == 1.0 and sc["score"] is None

    # Duplicate criterion_id rows are deduplicated (last wins)
    dup_rows = [
        {"criterion_id": "n1", "passed": True, "evidence_type": "agent_judgment"},
        {"criterion_id": "n1", "passed": True, "evidence_type": "agent_judgment"},
        {"criterion_id": "n2", "passed": False, "evidence_type": "agent_judgment"},
    ]
    sc_dup = checkpoint_score(dup_rows, ["n1", "n2"], [], [])
    assert sc_dup["new"] == 0.5 and sc_dup["judged"] == 2

    # undiscover is excluded from measured denominator (not counted as FAIL)
    undisc_rows = [
        {"criterion_id": "n1", "passed": True, "evidence_type": "scene_harness"},
        {"criterion_id": "n2", "passed": False, "evidence_type": "undiscover"},
    ]
    sc_u = checkpoint_score(undisc_rows, ["n1", "n2"], [], [])
    assert sc_u["new"] == 1.0 and sc_u["judged"] == 1


def test_item_key_order_independent_prompt_bound_and_best_group_pruning_and_bool_weights():
    t1 = SimpleNamespace(id="1", suite_id="s", prompt_id="p1", prompt="A", criteria_json=[
        {"id": "b", "description": "B"}, {"id": "a", "description": "A"},
    ], rubric_specification_json=None)
    t2 = SimpleNamespace(id="2", suite_id="s", prompt_id="p1", prompt="A", criteria_json=[
        {"id": "a", "description": "A"}, {"id": "b", "description": "B"},
    ], rubric_specification_json=None)
    assert _item_key(t1) == _item_key(t2)

    tp1 = SimpleNamespace(id="3", suite_id="s", prompt_id="p1", prompt="Build racing game",
                          criteria_json=None, rubric_specification_json=None)
    tp2 = SimpleNamespace(id="4", suite_id="s", prompt_id="p1", prompt="Build puzzle game",
                          criteria_json=None, rubric_specification_json=None)
    assert _item_key(tp1) != _item_key(tp2)

    # 12 disjoint high-count harnesses cannot crowd out 2 harnesses sharing 5 items
    items_by_h = {f"disjoint_{i}": {f"d_{i}_{j}" for j in range(6)} for i in range(12)}
    shared_set = {f"shared_{j}" for j in range(5)}
    items_by_h["pair_a"] = set(shared_set)
    items_by_h["pair_b"] = set(shared_set)
    group = _best_group(items_by_h, 5)
    assert group is not None and set(group[0]) == {"pair_a", "pair_b"}

    # Bool weights rejected everywhere
    with pytest.raises(ValidationError):
        HumanRubric(id="c1", text="t", weight=True)
    with pytest.raises(ValidationError):
        RubricBreakdown(criterion_id="c1", original_text="t", weight=True, requirements=[], atoms=[], unresolved=[])
    with pytest.raises(ValueError):
        trajectory_eval._criterion({"id": "c1", "description": "d", "weight": True})

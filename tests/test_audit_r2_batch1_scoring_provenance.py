"""Regression tests for Round 2 Blind Audit Batch 1 (Scoring, Provenance, Repeat & Leaderboard)."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import json
from pathlib import Path

import pytest
from PIL import Image
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.database import Base
from app.models import EvalTask, ModelRun
from app.routers.leaderboard_router import get_leaderboard
from app.services import atomic_scene, evidence_contract, judge_provenance, release_artifacts, scene_harness, scene_repeat, score_statistics, scoring, trajectory_eval
from probe_longhorizon.change_scoring import checkpoint_score
from scripts.release_readiness import evaluate


# ---------------------------------------------------------------------------
# A-P0-2: Reject NaN, out-of-range, bool, and inverted bounds in formal ranking
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("bad_scoring", [
    {"score_scope": "original_parent_rubrics", "evaluation_completed": True, "score_exact": True,
     "score_available": True, "score": float("nan"), "score_lower": float("nan"), "score_upper": float("nan")},
    {"score_scope": "original_parent_rubrics", "evaluation_completed": True, "score_exact": True,
     "score_available": True, "score": 5.0, "score_lower": 5.0, "score_upper": 5.0},
    {"score_scope": "original_parent_rubrics", "evaluation_completed": True, "score_exact": True,
     "score_available": True, "score": -0.2, "score_lower": -0.2, "score_upper": -0.2},
    {"score_scope": "original_parent_rubrics", "evaluation_completed": True, "score_exact": False,
     "score_available": True, "score": 0.5, "score_lower": 0.9, "score_upper": 0.5},
    {"score_scope": "original_parent_rubrics", "evaluation_completed": True, "score_exact": True,
     "score_available": True, "score": True, "score_lower": True, "score_upper": True},
])
def test_scene_ranking_eligibility_rejects_invalid_scores_and_inverted_bounds(bad_scoring):
    ok, reason, _ = score_statistics.scene_ranking_eligibility(bad_scoring)
    assert ok is False
    assert reason == "invalid_score_bounds"


# ---------------------------------------------------------------------------
# A-P0-4: enforce_score_admission rejects non-bool passed & partial contracts
# ---------------------------------------------------------------------------

def test_enforce_score_admission_rejects_non_bool_passed_and_partial_contracts():
    valid_contract = {
        "contract_version": evidence_contract.CONTRACT_VERSION,
        "protocol_version": evidence_contract.PROTOCOL_VERSION,
        "evaluation_mode": "scene",
        "evidence_method": "native_scene",
        "evidence_protocol": "scene_harness/native_scene-v1",
        "judge_harness": "h",
        "judge_model": "gpt-5.4",
        "reasoning_effort": "xhigh",
        "spec_sha256": "a" * 64,
        "source_sha256": "b" * 64,
        "plan_sha256": "c" * 64,
        "runtime_sha256": "d" * 64,
        "evidence_refs": [{"kind": "state", "event_index": 0}],
        "observed_verdict": "PASS",
        "execution_status": "completed",
        "coverage": 1.0,
        "admission_status": "accepted",
        "unknown_reason": None,
        "evaluator_code_sha256": "e" * 64,
        "reviewed_at": "2026-12-02T00:00:00+00:00",
        "dimension": "gameplay",
        "required_evidence": ["state"],
        "common_evidence": ["state"],
        "alternative_evidence": [],
        "selected_evidence_route": None,
    }
    row_int_passed = {
        "criterion_id": "C1",
        "evidence_type": "scene_harness",
        "passed": 1,
        "diagnostics": [{"atom_id": "C1.a1", "status": "FAIL", "evidence_contract": {**valid_contract, "observed_verdict": "FAIL"}}],
    }
    with pytest.raises(ValueError, match="passed must be a boolean"):
        evidence_contract.enforce_score_admission([row_int_passed])

    row_partial = {
        "criterion_id": "C1",
        "evidence_type": "scene_harness",
        "passed": True,
        "diagnostics": [
            {"atom_id": "C1.a1", "status": "PASS", "evidence_contract": valid_contract},
            {"atom_id": "C1.a2", "status": "FAIL"},
        ],
    }
    with pytest.raises(ValueError, match="partial evidence_contract"):
        evidence_contract.enforce_score_admission([row_partial])


# ---------------------------------------------------------------------------
# A-P0-5: release_readiness._evaluate_practical requires repeatability_verified
# ---------------------------------------------------------------------------

def test_release_practical_blocks_formal_ranking_on_unarbitrated_2slot_flip(monkeypatch):
    parents = [
        {"criterion_id": f"C{i}", "verdict": "PASS", "weight": 1,
         "processing_completed": True, "judgments_completed": True}
        for i in range(1, 5)
    ] + [
        {"criterion_id": "C5", "verdict": "UNKNOWN", "weight": 1,
         "processing_completed": True, "judgments_completed": True}
    ]
    tracks = score_statistics.score_tracks(parents)
    comb = tracks["combined"]
    monkeypatch.setattr(
        "app.services.release_artifacts.verify_release_artifacts",
        lambda *a, **k: {
            "ready": True,
            "full_task": True,
            "failed_reasons": [],
            "scope": {"kind": "task"},
            "checkpoints": [{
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
                "candidate": {
                    "cases": [
                        {"atom_id": "C5.a1", "case_id": "default", "judgment_completed": True,
                         "stable": False, "verdicts": ["PASS", "FAIL"], "verdict": "UNKNOWN"}
                    ]
                },
                "score_tracks": tracks,
            }],
        },
    )
    rep = evaluate({"task": "T001", "final_checkpoint": 1})
    assert rep["formal_ranking"] is False
    assert rep["formal_ranking_reason"] == "repeatability_unverified"


# ---------------------------------------------------------------------------
# A-P0-6 & A-P0-7: trajectory_eval.summarize + change_scoring absence dedupe
# ---------------------------------------------------------------------------

def test_trajectory_eval_summarize_excludes_adapter_withheld_and_marks_missing_absences_unverified():
    rounds = [{
        "round": 1,
        "entry": "build",
        "task_status": "completed",
        "new_ids": ["n1", "n2"],
        "regression_ids": [],
        "absence_ids": {"rem1": "behavior"},
        "run": {
            "id": "r1",
            "status": "completed",
            "score": 0.5,
            "judge_results": [
                {"criterion_id": "n1", "passed": True, "evidence_type": "scene_harness"},
                {"criterion_id": "n2", "passed": False, "evidence_type": "adapter_withheld"},
                # rem1 is missing -> must be UNVERIFIED, NOT silently omitted to inflate score
            ],
        },
    }]
    summary = trajectory_eval.summarize(rounds)
    r0 = summary["rounds"][0]
    assert r0["new"] == 1.0  # adapter_withheld excluded from denominator
    assert r0["rem"] is None
    assert r0["score"] is None  # planned absence was unverified -> cannot renormalize out


def test_change_scoring_deduplicates_absence_results_by_assertion_id():
    absences = [
        {"assertion_id": "a1", "verdict": "FAIL"},
        {"assertion_id": "a2", "verdict": "PASS"},
        {"assertion_id": "a2", "verdict": "PASS"},
        {"assertion_id": "a2", "verdict": "PASS"},
    ]
    sc = checkpoint_score([], [], [], absences)
    assert sc["rem"] == pytest.approx(0.5)


# ---------------------------------------------------------------------------
# A-P0-1: Anthropic post-message_stop rejection + capacity check with static_prefix
# ---------------------------------------------------------------------------

def test_anthropic_stream_envelope_rejects_post_message_stop_event():
    raw = (
        b'data: {"type":"message_start","message":{"id":"m1","model":"claude-test","usage":{"input_tokens":10}}}\n\n'
        b'data: {"type":"content_block_start","index":0,"content_block":{"type":"text","text":""}}\n\n'
        b'data: {"type":"content_block_delta","index":0,"delta":{"type":"text_delta","text":"hi"}}\n\n'
        b'data: {"type":"message_delta","delta":{"stop_reason":"end_turn"},"usage":{"output_tokens":2}}\n\n'
        b'data: {"type":"message_stop"}\n\n'
        b'data: {"type":"message_delta","delta":{"stop_reason":"max_tokens"}}\n\n'
    )
    with pytest.raises(ValueError, match="after Anthropic message_stop"):
        judge_provenance.anthropic_stream_envelope(raw)


def test_transformed_wire_image_rejects_high_frequency_checkerboard(tmp_path):
    # Solid gray vs high-frequency 2x2 black/white checkerboard (same 16x16 mean, high LANCZOS MAD)
    shots = tmp_path / "screenshots"
    shots.mkdir()
    orig = Image.new("RGB", (64, 64), (128, 128, 128))
    orig_buf = io.BytesIO()
    orig.save(orig_buf, format="PNG")
    orig_bytes = orig_buf.getvalue()
    (shots / "s0.png").write_bytes(orig_bytes)

    chk = Image.new("RGB", (64, 64))
    px = chk.load()
    for y in range(64):
        for x in range(64):
            v = 255 if ((x // 2) + (y // 2)) % 2 == 0 else 0
            px[x, y] = (v, v, v)
    wire_buf = io.BytesIO()
    chk.save(wire_buf, format="JPEG", quality=90)
    wire_b64 = base64.b64encode(wire_buf.getvalue()).decode()

    verified = {
        "api_request": {
            "messages": [{
                "role": "user",
                "content": [
                    {"type": "text", "text": "judge"},
                    {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{wire_b64}"}},
                ],
            }]
        }
    }
    process = {
        "images": [{
            "path": "screenshots/s0.png",
            "name": "s0.png",
            "sha256": hashlib.sha256(orig_bytes).hexdigest(),
            "transport_reencoded": True,
        }]
    }
    with pytest.raises(release_artifacts.ArtifactError, match="visually diverges"):
        release_artifacts._verify_transformed_wire_images(tmp_path, verified, process)


# ---------------------------------------------------------------------------
# A-P1: 3-slot UNKNOWN majority, segmented _slots_disagree, BLOCKED_ADAPTER guard,
#       leaderboard unstamped failures + retried item dedupe
# ---------------------------------------------------------------------------

def test_repeatability_verified_accepts_3slot_unknown_majority():
    summary = {
        "all_state_agreement": False,
        "cases": [{"judgments_completed": True, "all_state_agreement": False, "majority": "UNKNOWN"}],
    }
    assert scene_repeat.repeatability_verified(summary) is True


def test_slots_disagree_detects_segmented_host_validation_rejected():
    v1 = {"scenarios": [{"id": "s1", "checks": [{"atom_id": "a1", "case_id": "c1", "status": "PASS"}]}]}
    v2 = {"scenarios": [{"id": "s1", "checks": [{"atom_id": "a1", "case_id": "c1", "status": "PASS"}]}]}
    checked_1 = [{"diagnostics": [{"atom_id": "a1", "case_id": "c1", "scenario_id": "s0",
                                   "segments": [{"scenario_id": "s1", "unknown_reason": "host_validation_rejected"}]}]}]
    checked_2 = [{"diagnostics": [{"atom_id": "a1", "case_id": "c1", "scenario_id": "s0",
                                   "segments": [{"scenario_id": "s1", "status": "PASS"}]}]}]
    assert scene_harness._slots_disagree([v1, v2], checked_slots=[checked_1, checked_2]) is True


def test_scoring_row_completed_blocks_decided_by_required_failure_with_blocked_adapter_sibling():
    criteria = [{"id": "C1", "description": "d", "weight": 1}]
    rows = [{
        "criterion_id": "C1",
        "evidence_type": "scene_harness",
        "passed": False,
        "decided_by_required_failure": True,
        "required_case_count": 2,
        "completed_case_count": 1,
        "diagnostics": [
            {"atom_id": "C1.a1", "status": "FAIL", "judgment_completed": True},
            {"atom_id": "C1.a2", "status": "BLOCKED_ADAPTER", "judgment_completed": False},
        ],
    }]
    outcome, _ = scoring.score_run(criteria, rows)
    assert outcome.evaluation_completed is False


def test_leaderboard_scene_protocol_retains_unstamped_gen_failures_and_dedupes_retried_items(tmp_path):
    async def _run():
        engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'lb.db'}")
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        Session = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

        async with Session() as db:
            t1 = EvalTask(id="t1", prompt="p1", judge_model="j", judge_harness="h", status="completed",
                          suite_id="s1", prompt_id="item1", criteria_json=[])
            t2 = EvalTask(id="t2", prompt="p2", judge_model="j", judge_harness="h", status="failed",
                          suite_id="s1", prompt_id="item2", criteria_json=[])
            db.add_all([t1, t2])
            scored_metrics = {
                "scoring_mode": "scene_harness",
                "scoring": {
                    "score_scope": "original_parent_rubrics",
                    "evaluation_completed": True,
                    "score_exact": True,
                    "score_available": True,
                    "score": 0.8,
                    "score_lower": 0.8,
                    "score_upper": 0.8,
                    "formal_ranking": True,
                    "repeatability_verified": True,
                },
                "scene_evidence": {
                    "repeatability_verified": True,
                    "formal_ranking": True,
                    "independent_judgments": 2,
                    "evaluator_code_sha256": "e" * 64,
                },
            }
            # item1: failed once before judging (unstamped), then succeeded on retry -> should NOT double-count as failed
            # item2: failed before judging (unstamped), never succeeded -> MUST count as 1 failed_count under scene_harness
            db.add_all([
                ModelRun(id="r1f", task_id="t1", model="mA", display_name="mA", status="failed", metrics_json={}),
                ModelRun(id="r1ok", task_id="t1", model="mA", display_name="mA", status="completed", score=0.8, metrics_json=scored_metrics),
                ModelRun(id="r2f", task_id="t2", model="mA", display_name="mA", status="failed", metrics_json={}),
            ])
            await db.commit()
            res = await get_leaderboard(board="all", scoring_protocol="scene_harness", db=db)
        await engine.dispose()
        assert len(res["harnesses"]) == 1
        h = res["harnesses"][0]
        assert h["task_count"] == 1
        assert h["failed_count"] == 1  # only item2; item1 retry succeeded
        assert h["completion_rate"] == 0.5

    asyncio.run(_run())

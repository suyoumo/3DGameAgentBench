"""Unit tests for probe_longhorizon/change_scoring.py (CHANGE_PROTOCOL.md §4 计分)."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from probe_longhorizon.change_scoring import (
    W_NEW, W_REG, W_REM,
    checkpoint_score,
    trajectory_score,
)


def row(cid, passed, evidence="agent_judgment"):
    return {"criterion_id": cid, "passed": passed, "evidence_type": evidence}


class TestCheckpointScoreComponents:
    def test_three_components_and_weighted_sum(self):
        rows = [
            row("a", True), row("b", False),   # new: 1/2
            row("c", True), row("d", True),    # reg: 2/2
        ]
        absence = [{"assertion_id": "x", "verdict": "PASS"}]  # rem: 1/1
        sc = checkpoint_score(rows, ["a", "b"], ["c", "d"], absence)
        assert sc["new"] == 0.5
        assert sc["reg"] == 1.0
        assert sc["rem"] == 1.0
        assert sc["score"] == pytest.approx(0.4 * 0.5 + 0.4 * 1.0 + 0.2 * 1.0)
        assert sc["judged"] == 4
        assert sc["full_rewrite"] is None  # 由调用方填入

    def test_rem_ignores_unverified_and_skip_instead_of_zeroing_model(self):
        # PR #218 R3-033: runner-side UNVERIFIED/SKIP must not be penalized as model 0.
        absence = [{"assertion_id": "x", "verdict": "PASS"},
                   {"assertion_id": "y", "verdict": "FAIL"},
                   {"assertion_id": "z", "verdict": "UNVERIFIED"},
                   {"assertion_id": "w", "verdict": "SKIP"}]
        sc = checkpoint_score([], [], [], absence)
        assert sc["rem"] == pytest.approx(0.5)
        assert sc["score"] == pytest.approx(0.5)

        all_unverified = [{"assertion_id": "z", "verdict": "UNVERIFIED", "reason": "runner_error"}]
        sc_u = checkpoint_score([], [], [], all_unverified)
        assert sc_u["rem"] is None
        assert sc_u["score"] is None
        assert sc_u["judged"] == 0

    def test_rows_outside_id_sets_ignored(self):
        rows = [row("a", True), row("absent:x", False), row("zzz", False)]
        sc = checkpoint_score(rows, ["a"], [], [])
        assert sc["new"] == 1.0
        assert sc["score"] == 1.0


class TestNotEvaluated:
    def test_not_evaluated_leaves_denominator(self):
        rows = [row("a", True), row("b", False, evidence="not_evaluated")]
        sc = checkpoint_score(rows, ["a", "b"], [], [])
        assert sc["new"] == 1.0        # b 移出分母，不是 1/2
        assert sc["judged"] == 1

    def test_all_not_evaluated_component_is_none(self):
        rows = [row("a", False, evidence="not_evaluated")]
        sc = checkpoint_score(rows, ["a"], ["a"], [])
        assert sc["new"] is None
        assert sc["reg"] is None
        assert sc["rem"] is None
        assert sc["score"] is None     # 无证据不记 0


class TestNoneRenormalization:
    def test_empty_regression_renormalizes(self):
        # build 轮：无回归判据，权重 new 0.4/0.6、rem 0.2/0.6
        rows = [row("a", True)]
        absence = [{"assertion_id": "x", "verdict": "FAIL"}]
        sc = checkpoint_score(rows, ["a"], [], absence)
        assert sc["reg"] is None
        assert sc["score"] == pytest.approx((W_NEW * 1.0 + W_REM * 0.0) / (W_NEW + W_REM))

    def test_empty_absence_renormalizes(self):
        # 无缺席检查：rem=None，new/reg 按 0.5/0.5
        rows = [row("a", True), row("b", False)]
        sc = checkpoint_score(rows, ["a"], ["b"], [])
        assert sc["rem"] is None
        assert sc["score"] == pytest.approx((W_NEW * 1.0 + W_REG * 0.0) / (W_NEW + W_REG))

    def test_single_component_gets_full_weight(self):
        rows = [row("a", True), row("b", True)]
        sc = checkpoint_score(rows, [], ["a", "b"], [])
        assert sc["new"] is None and sc["rem"] is None
        assert sc["score"] == 1.0

    def test_all_empty_is_none(self):
        sc = checkpoint_score([], [], [], [])
        assert sc["score"] is None
        assert sc["judged"] == 0


class TestTrajectoryScore:
    def test_mean_final_per_checkpoint(self):
        cps = [{"score": 0.5}, {"score": 0.7}, {"score": 0.9}]
        t = trajectory_score(cps)
        assert t["trajectory"] == pytest.approx((0.5 + 0.7 + 0.9) / 3)
        assert t["final"] == 0.9
        assert t["per_checkpoint"] == [0.5, 0.7, 0.9]

    def test_none_scores_invalidate_trajectory_but_keep_per_checkpoint_list(self):
        # Closure recheck: missing/unmeasured rounds must not be silently dropped from trajectory mean.
        t = trajectory_score([{"score": 0.5}, {"score": None}, {"score": 1.0}])
        assert t["trajectory"] is None
        assert t["final"] == 1.0
        assert t["per_checkpoint"] == [0.5, None, 1.0]

    def test_stalled_aggregates_any(self):
        t = trajectory_score([{"score": 0.5, "stalled": False},
                              {"score": 0.4, "stalled": True},
                              {"score": 0.6, "stalled": False}])
        assert t["stalled"] is True
        t2 = trajectory_score([{"score": 0.5, "stalled": False}])
        assert t2["stalled"] is False

    def test_full_rewrites_counts(self):
        t = trajectory_score([{"score": 0.5, "full_rewrite": False},
                              {"score": 0.4, "full_rewrite": True},
                              {"score": 0.6, "full_rewrite": True}])
        assert t["full_rewrites"] == 2

    def test_empty(self):
        t = trajectory_score([])
        assert t == {"trajectory": None, "final": None, "per_checkpoint": [],
                     "stalled": False, "full_rewrites": 0}

"""test_build_budget — 预算推荐测试（三分档 + p75 超时 + 计数器/escalation）。

全部离线纯计算，零网络、零凭据、无任何题目硬编码。运行：

    python3 -m unittest test_build_budget -v    # 或 pytest test_build_budget.py
"""
from __future__ import annotations

import json
import os
import tempfile
import unittest

from build_budget import (
    BuildBudgetConfig,
    BuildBudgetManager,
    complexity_from_spec,
    percentile75,
    recommend_output_tokens,
    recommend_timeout,
)
from synthetic_transport import ONE_SIZE_FITS_ALL_TOKENS, TIER_TOKENS


def spec(parent="parent-a", atoms=None, scenarios=None, **extra):
    value = {"parent": parent}
    if atoms is not None:
        value["atoms"] = atoms
    if scenarios is not None:
        value["scenarios"] = scenarios
    value.update(extra)
    return value


class ComplexityTierTests(unittest.TestCase):
    """条款 1：atom 数 × 场景数 -> 三分档，不再 65536 一刀切。"""

    def test_three_tiers_by_score(self):
        cases = [
            # (atoms, scenarios, expected_tier, expected_tokens)
            (2, 2, "simple", 16384),    # score 4  < 5
            (1, 4, "simple", 16384),    # score 4
            (3, 2, "medium", 32768),    # score 6  in 5..15
            (5, 1, "medium", 32768),    # score 5  下边界含
            (5, 3, "medium", 32768),    # score 15 上边界含
            (1, 16, "complex", 65536),  # score 16 > 15（裁决：复杂档顶格 64K）
            (4, 5, "complex", 65536),   # score 20
        ]
        for atoms, scenarios, tier, tokens in cases:
            with self.subTest(atoms=atoms, scenarios=scenarios):
                manager = BuildBudgetManager()
                budget = manager.recommend_budget(
                    spec(atoms=atoms, scenarios=scenarios))
                self.assertTrue(budget.allowed)
                self.assertEqual(budget.tier, tier)
                self.assertEqual(budget.max_output_tokens, tokens)
                self.assertEqual(budget.complexity_score, atoms * scenarios)

    def test_65536_only_for_complex_tier(self):
        # 裁决 2026-11-16：一刀切 65536 被废除，但复杂档保留 64K 顶格
        # （driver 阶梯 16K/32K/64K；历史 64000 截断说明复杂 build 需要完整 64K）
        manager = BuildBudgetManager()
        simple = manager.recommend_budget(spec(parent="s", atoms=2, scenarios=2))
        medium = manager.recommend_budget(spec(parent="m", atoms=3, scenarios=3))
        complex_ = manager.recommend_budget(spec(parent="c", atoms=9, scenarios=9))
        self.assertEqual(simple.max_output_tokens, 16384)
        self.assertEqual(medium.max_output_tokens, 32768)
        self.assertEqual(complex_.max_output_tokens, 65536)
        self.assertLess(simple.max_output_tokens, ONE_SIZE_FITS_ALL_TOKENS)
        self.assertLess(medium.max_output_tokens, ONE_SIZE_FITS_ALL_TOKENS)
        # spec 不可得的兜底也绝不擅自上 64K
        unknown = manager.recommend_budget(spec(parent="u"))
        self.assertEqual(unknown.max_output_tokens, 32768)
        self.assertEqual(TIER_TOKENS, (16384, 32768, 65536))

    def test_config_rejects_tiers_beyond_driver_ladder(self):
        with self.assertRaises(ValueError):
            BuildBudgetConfig(tier_max_output_tokens=(16384, 32768, 98304))
        with self.assertRaises(ValueError):
            BuildBudgetConfig(tier_max_output_tokens=(131072, 131072, 131072))
        # 65536 允许（复杂档顶格）
        BuildBudgetConfig(tier_max_output_tokens=(16384, 32768, 65536))

    def test_atoms_only_spec_defaults_scenarios_to_one(self):
        # 等价于纯 atom 数分档（任务条款"<5 atom"的字面形态）
        self.assertEqual(complexity_from_spec({"atoms": 4}), (4, 1, 4))
        manager = BuildBudgetManager()
        self.assertEqual(manager.recommend_budget(spec(atoms=4)).tier, "simple")
        self.assertEqual(manager.recommend_budget(spec(atoms=5)).tier, "medium")
        self.assertEqual(manager.recommend_budget(spec(atoms=16)).tier, "complex")

    def test_list_valued_keys_count_length(self):
        self.assertEqual(
            complexity_from_spec({"atoms": ["a"] * 6,
                                  "scenarios": ["s"] * 3}),
            (6, 3, 18))
        self.assertEqual(
            complexity_from_spec({"atomic_checks": [1, 2, 3],
                                  "scenario_count": 2}),
            (3, 2, 6))

    def test_unresolvable_spec_falls_back_to_medium(self):
        manager = BuildBudgetManager()
        budget = manager.recommend_budget(spec())    # 无 atoms/scenarios
        self.assertEqual(budget.tier, "medium")
        self.assertEqual(budget.max_output_tokens, 32768)
        self.assertTrue(any("never the 65536" in note for note in budget.notes))
        self.assertIsNone(budget.complexity_score)

    def test_custom_tier_thresholds(self):
        config = BuildBudgetConfig(simple_below=10, complex_above=100,
                                   tier_max_output_tokens=(111, 222, 333))
        manager = BuildBudgetManager(config=config)
        self.assertEqual(
            manager.recommend_budget(spec(atoms=3, scenarios=3)).max_output_tokens,
            111)
        self.assertEqual(
            manager.recommend_budget(spec(atoms=4, scenarios=4)).max_output_tokens,
            222)
        self.assertEqual(
            manager.recommend_budget(spec(atoms=11, scenarios=11)).max_output_tokens,
            333)


class PercentileTests(unittest.TestCase):
    def test_p75_linear_interpolation(self):
        self.assertEqual(percentile75([100]), 100.0)
        self.assertEqual(percentile75([100, 200]), 175.0)   # rank 0.75
        self.assertEqual(percentile75([100, 200, 300]), 250.0)
        self.assertEqual(percentile75([100, 200, 300, 400]), 325.0)
        self.assertEqual(percentile75([400, 100, 300, 200]), 325.0)  # 无序输入

    def test_p75_empty_raises(self):
        with self.assertRaises(ValueError):
            percentile75([])


class TimeoutTests(unittest.TestCase):
    """条款 2：超时 = 历史成功 build 的 p75，而非固定 600s。"""

    def test_no_history_falls_back_to_600(self):
        manager = BuildBudgetManager()
        budget = manager.recommend_budget(spec(atoms=2, scenarios=2))
        self.assertEqual(budget.timeout_seconds, 600.0)
        self.assertEqual(budget.timeout_basis, "fallback_no_history")
        self.assertIsNone(budget.timeout_p75_seconds)

    def test_short_history_still_falls_back(self):
        manager = BuildBudgetManager()
        manager.note_build_success(100.0, parent="p")
        manager.note_build_success(150.0, parent="p")
        budget = manager.recommend_budget(spec(atoms=2, scenarios=2))
        self.assertEqual(budget.timeout_seconds, 600.0)      # < 3 样本
        self.assertEqual(budget.timeout_sample_count, 2)

    def test_p75_history_drives_timeout(self):
        manager = BuildBudgetManager()
        for duration in (100.0, 200.0, 300.0, 400.0):
            manager.note_build_success(duration, parent="p")
        budget = manager.recommend_budget(spec(atoms=2, scenarios=2))
        self.assertEqual(budget.timeout_basis, "p75_history")
        self.assertEqual(budget.timeout_p75_seconds, 325.0)
        self.assertEqual(budget.timeout_seconds, 325.0)
        self.assertEqual(budget.timeout_sample_count, 4)

    def test_floor_applies_to_tiny_histories(self):
        config = BuildBudgetConfig(timeout_floor_seconds=60.0)
        manager = BuildBudgetManager(config=config)
        for duration in (10.0, 20.0, 30.0):
            manager.note_build_success(duration, parent="p")
        budget = manager.recommend_budget(spec(atoms=2, scenarios=2))
        self.assertEqual(budget.timeout_seconds, 60.0)       # p75=25 -> floor 60

    def test_cap_applies_to_huge_histories(self):
        config = BuildBudgetConfig(timeout_cap_seconds=480.0)
        manager = BuildBudgetManager(config=config)
        for duration in (600.0, 700.0, 800.0):
            manager.note_build_success(duration, parent="p")
        budget = manager.recommend_budget(spec(atoms=2, scenarios=2))
        self.assertEqual(budget.timeout_seconds, 480.0)

    def test_stateless_helpers(self):
        self.assertEqual(recommend_output_tokens({"atoms": 2, "scenarios": 2}),
                         ("simple", 16384))
        timeout, basis, p75, count = recommend_timeout([100, 200, 300, 400])
        self.assertEqual((timeout, basis, p75, count),
                         (325.0, "p75_history", 325.0, 4))


class CounterEscalationTests(unittest.TestCase):
    """条款 3：每父项 build 计数器 + 上限 3，超出需 MAIN 批准并记 escalation。"""

    def test_cap_three_then_refusal_then_main_approval(self):
        manager = BuildBudgetManager()
        for attempt in (1, 2, 3):
            budget = manager.recommend_budget(spec(atoms=2, scenarios=2))
            self.assertTrue(budget.allowed, attempt)
            self.assertEqual(budget.build_attempt, attempt)
            self.assertFalse(budget.requires_main_approval)
        # 第 4 次：拒绝，记 escalation，不消耗名额
        refused = manager.recommend_budget(spec(atoms=2, scenarios=2))
        self.assertFalse(refused.allowed)
        self.assertTrue(refused.requires_main_approval)
        self.assertEqual(refused.build_attempt, 4)
        self.assertEqual(refused.builds_cap, 3)
        self.assertEqual(refused.escalation["event"],
                         "build_cap_exceeded_escalation")
        self.assertEqual(manager.builds_used("parent-a"), 3)
        # 仍是第 4 次（拒绝没消耗名额），带 MAIN 批准 -> 放行 + 批准事件
        approved = manager.recommend_budget(
            spec(atoms=2, scenarios=2,
                 main_approval={"approved_by": "MAIN", "run": "r-1"}))
        self.assertTrue(approved.allowed)
        self.assertEqual(approved.build_attempt, 4)
        self.assertTrue(approved.requires_main_approval)
        self.assertEqual(approved.escalation["event"],
                         "build_cap_exceeded_main_approved")
        self.assertEqual(approved.escalation["approval"]["approved_by"], "MAIN")
        self.assertEqual(manager.builds_used("parent-a"), 4)
        # 第 5 次仍需批准
        again = manager.recommend_budget(spec(atoms=2, scenarios=2))
        self.assertFalse(again.allowed)

    def test_counters_are_per_parent(self):
        manager = BuildBudgetManager()
        for _ in range(3):
            manager.recommend_budget(spec(parent="parent-a", atoms=2, scenarios=2))
        other = manager.recommend_budget(spec(parent="parent-b", atoms=2, scenarios=2))
        self.assertTrue(other.allowed)
        self.assertEqual(other.build_attempt, 1)
        self.assertEqual(other.parent, "parent-b")

    def test_parent_key_spelling_accepted(self):
        manager = BuildBudgetManager()
        budget = manager.recommend_budget({"parent_key": "p-by-key",
                                           "atoms": 2, "scenarios": 2})
        self.assertEqual(budget.parent, "p-by-key")

    def test_missing_parent_raises(self):
        manager = BuildBudgetManager()
        with self.assertRaises(ValueError):
            manager.recommend_budget({"atoms": 2, "scenarios": 2})

    def test_cap_configurable(self):
        manager = BuildBudgetManager(
            config=BuildBudgetConfig(max_builds_per_parent=1))
        self.assertTrue(manager.recommend_budget(spec()).allowed)
        self.assertFalse(manager.recommend_budget(spec()).allowed)


class PersistenceTests(unittest.TestCase):
    def test_state_survives_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            first = BuildBudgetManager(state_dir=tmp)
            for duration in (100.0, 200.0, 300.0, 400.0):
                first.note_build_success(duration, parent="parent-a")
            first.recommend_budget(spec())
            first.recommend_budget(spec())

            reloaded = BuildBudgetManager(state_dir=tmp)
            self.assertEqual(reloaded.builds_used("parent-a"), 2)
            budget = reloaded.recommend_budget(spec())
            self.assertEqual(budget.build_attempt, 3)
            self.assertEqual(budget.timeout_basis, "p75_history")   # 历史也在
            self.assertEqual(budget.timeout_seconds, 325.0)

    def test_events_ledger_written(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = BuildBudgetManager(state_dir=tmp)
            for _ in range(3):
                manager.recommend_budget(spec())
            manager.recommend_budget(spec())                        # 拒绝
            manager.recommend_budget(spec(main_approval=True))     # 批准
            path = os.path.join(tmp, "build-budget-events.jsonl")
            self.assertTrue(os.path.isfile(path))
            events = [json.loads(line) for line in
                      open(path, encoding="utf-8") if line.strip()]
            kinds = [event["event"] for event in events]
            self.assertEqual(kinds.count("budget_recommended"), 4)
            self.assertEqual(kinds.count("budget_refused"), 1)
            self.assertIn("build_cap_exceeded_escalation", kinds)
            self.assertIn("build_cap_exceeded_main_approved", kinds)
            refused = next(e for e in events if e["event"] == "budget_refused")
            self.assertEqual(refused["parent"], "parent-a")
            self.assertFalse(refused["allowed"])

    def test_history_cap(self):
        manager = BuildBudgetManager(
            config=BuildBudgetConfig(history_cap=5, timeout_min_samples=3))
        for duration in range(20):
            manager.note_build_success(float(duration + 1))
        self.assertEqual(len(manager.history), 5)
        # 只保留最后 5 个：16..20 -> p75 = 19
        budget = manager.recommend_budget(spec())
        self.assertEqual(budget.timeout_p75_seconds, 19.0)


class BudgetRecordTests(unittest.TestCase):
    def test_as_dict_shape(self):
        manager = BuildBudgetManager()
        budget = manager.recommend_budget(spec(atoms=3, scenarios=4))
        record = budget.as_dict()
        self.assertEqual(record["schema"], "build-budget/v1")
        self.assertEqual(record["score_formula"], "atoms*scenarios")
        self.assertEqual(record["complexity_score"], 12)
        self.assertEqual(record["max_output_tokens"], 32768)
        self.assertTrue(record["allowed"])
        for key in ("parent", "build_attempt", "builds_cap", "tier",
                    "timeout_seconds", "timeout_basis"):
            self.assertIn(key, record)


if __name__ == "__main__":
    unittest.main()

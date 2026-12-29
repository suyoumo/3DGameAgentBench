"""Tests for the simplified mining gate; standard-library unittest only.

Run from the project root:
    python3 -m unittest discover -s tests -p test_mining_gate.py -v
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

from mining_module.gate_stats import parent_measurement, weighted_summary
import gate_fixtures as F

PROJECT_DIR = Path(__file__).resolve().parents[1]
EXIT_BY_VERDICT = {"PASS": 0, "FAIL": 1, "INSUFFICIENT_DATA": 2}
PUBLIC_IDS = [f"P{i + 1:02d}" for i in range(10)]
PASS2 = ["PASS", "PASS"]
FAIL2 = ["FAIL", "FAIL"]
UNVERIFIABLE2 = ["UNVERIFIABLE", "UNVERIFIABLE"]

DISTINCT_TEXTS = [
    "切换装备面板时拖拽物品跨栏，关闭面板前抓取中的物件不得掉回背包，重开后栏位编号与拖拽前一致",
    "在暂停菜单打开的情况下连续按跳跃与冲刺，恢复游戏后角色不应叠加两次位移，体力只扣减一次",
    "镜头贴近墙体时旋转视角，墙体不得穿透显示为内侧，退出贴墙后视野恢复为第三人称距离",
    "连按攻击键第四段取消后立刻按防御，格挡判定应覆盖取消帧，且攻击计数器回到第一段",
    "存档写入过程中强退再启动，读档界面应拒绝损坏槽位并保留上一份可用存档的进度",
    "把窗口缩到最小尺寸后打开背包，格子不得重叠，鼠标点击仍命中预期栏位而不是相邻格",
    "在对话推进中按 Esc 跳过，跳过不得越过尚未解锁的选项，返回后当前说话人保持不变",
    "连续三次拾取同一类消耗品，堆叠上限触发时应生成新格而不是让数量溢出为负数",
    "Boss 进入二阶段瞬间同时按闪避与技能，闪避无敌帧与技能消耗各自只结算一次",
    "在低帧率下连续跳跃踩踏平台边缘，落地判定不得把角色推入平台内部",
    "切换语言后重新载入界面，货币单位与时间格式同步变化，历史文本不被截断",
    "打开地图标记路径点后传送，到达后标记应自动清除且小地图不残留旧路径残影",
]


def make_mined_parents(count: int) -> list[dict[str, Any]]:
    categories = F.default_mined_categories(count)
    return [
        F.mined_parent(
            f"H{index + 1:02d}",
            name=f"边界检查 {index + 1}",
            text=DISTINCT_TEXTS[index],
            category=categories[index],
            track="public_sharpened" if index % 2 == 0 else "hidden_implicit",
        )
        for index in range(count)
    ]


def all_public_pass() -> dict[str, list[str]]:
    return {pid: list(PASS2) for pid in PUBLIC_IDS}


def uniform_models(
    mined: dict[str, list[str]],
    public: dict[str, list[str]] | None = None,
) -> dict[str, dict[str, list[str]]]:
    return {model: {**(all_public_pass() if public is None else public), **mined} for model in F.MODELS}


def parent_verdicts(pass_count: int, total_count: int, prefix: str = "P") -> dict[str, list[str]]:
    return {
        f"{prefix}{index + 1:02d}": list(PASS2 if index < pass_count else FAIL2)
        for index in range(total_count)
    }


class GateTestBase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmpdir.name)

    def tearDown(self) -> None:
        self._tmpdir.cleanup()

    def assert_verdict(self, report: dict[str, Any], expected: str) -> None:
        self.assertEqual(
            report.get("verdict"),
            expected,
            msg=json.dumps(report.get("checks"), ensure_ascii=False, indent=2),
        )
        self.assertEqual(report.get("exit_code"), EXIT_BY_VERDICT[expected])
        self.assertEqual(report.get("schema_version"), "mining-gate/v1")

    def assert_check(self, report: dict[str, Any], check_id: str, expected: str) -> None:
        self.assertEqual(F.check_status(report, check_id), expected)

    def stage2_case(
        self,
        mined: dict[str, list[str]],
        *,
        public: dict[str, list[str]] | None = None,
        scored_mined_ids: list[str] | None = None,
        history_verdicts: dict[str, dict[str, list[str]]] | None = None,
    ) -> F.Stage2Case:
        public = all_public_pass() if public is None else public
        return F.build_stage2_case(
            self.tmp_path,
            public_ids=list(public),
            mined_ids=list(mined),
            model_verdicts=uniform_models(mined, public),
            scored_mined_ids=scored_mined_ids,
            history_verdicts=history_verdicts,
        )


class Stage1Tests(GateTestBase):
    def test_stage1_normal_pass(self) -> None:
        report = F.build_stage1_case(self.tmp_path, parents=make_mined_parents(9)).run()
        self.assert_verdict(report, "PASS")
        self.assertIn(F.check_status(report, "S1-1"), {"PASS", "WARN"})
        for check_id in ("S1-2", "S1-3", "S1-4", "S1-5", "S1-6", "S1-7"):
            self.assertIn(F.check_status(report, check_id), {"PASS", "WARN"})

    def test_stage1_count_above_suggestion_warns_but_passes(self) -> None:
        report = F.build_stage1_case(
            self.tmp_path, suggested=9, parents=make_mined_parents(12)
        ).run()
        self.assert_verdict(report, "PASS")
        self.assert_check(report, "S1-1", "WARN")
        metrics = F.check_metrics(report, "S1-1")
        self.assertEqual(metrics["suggested"], 9)
        self.assertEqual(metrics["actual"], 12)

    def test_stage1_missing_would_fail_evidence_fails(self) -> None:
        parents = make_mined_parents(9)
        parents[0]["would_fail"] = {"evidence_refs": []}
        parents[1]["would_fail"] = {"evidence_refs": [{"file": "", "quote": ""}]}
        report = F.build_stage1_case(self.tmp_path, parents=parents).run()
        self.assert_verdict(report, "FAIL")
        self.assert_check(report, "S1-3", "FAIL")

    def test_intermediate_public_sharpened_passes(self) -> None:
        parents = [
            F.mined_parent(
                "M01", track="public_sharpened", round_no=6, verify_checkpoints=[6, 7]
            )
        ]
        report = F.build_stage1_case(
            self.tmp_path, parents=parents, total_rounds=7, round_no=6
        ).run()
        self.assert_verdict(report, "PASS")
        self.assert_check(report, "S1-6", "PASS")

    def test_hidden_implicit_before_final_round_fails(self) -> None:
        parents = [F.mined_parent("M01", track="hidden_implicit", round_no=6)]
        report = F.build_stage1_case(
            self.tmp_path, parents=parents, total_rounds=7, round_no=6
        ).run()
        self.assert_verdict(report, "FAIL")
        self.assert_check(report, "S1-6", "FAIL")

    def test_verify_checkpoint_beyond_final_fails(self) -> None:
        parents = [F.mined_parent("M01", round_no=7, verify_checkpoints=[7, 8])]
        report = F.build_stage1_case(self.tmp_path, parents=parents, total_rounds=7).run()
        self.assert_verdict(report, "FAIL")
        self.assert_check(report, "S1-6", "FAIL")

    def test_verify_checkpoints_must_strictly_increase(self) -> None:
        parents = [F.mined_parent("M01", round_no=6, verify_checkpoints=[6, 7, 7])]
        report = F.build_stage1_case(
            self.tmp_path, parents=parents, total_rounds=7, round_no=6
        ).run()
        self.assert_verdict(report, "FAIL")
        self.assert_check(report, "S1-6", "FAIL")

    def test_missing_verify_checkpoints_warns_and_defaults_to_source(self) -> None:
        parents = [F.mined_parent("M01", round_no=7)]
        del parents[0]["verify_checkpoints"]
        report = F.build_stage1_case(self.tmp_path, parents=parents, total_rounds=7).run()
        self.assert_verdict(report, "PASS")
        self.assert_check(report, "S1-6", "WARN")
        warnings = " ".join(F.checks_by_id(report)["S1-6"].get("warnings") or [])
        self.assertIn("verify_checkpoints", warnings)


class Stage2Tests(GateTestBase):
    def incomplete_public_case(self, mined: dict[str, list[str]]) -> F.Stage2Case:
        public = {"P01": list(PASS2), "P02": list(UNVERIFIABLE2)}
        return F.build_stage2_case(
            self.tmp_path,
            public_ids=list(public),
            mined_ids=list(mined),
            model_verdicts=uniform_models(mined, public),
        )

    def overall_case(
        self,
        public_rounds: list[dict[str, list[str]]],
        mined: dict[str, list[str]],
        *,
        scored_rounds: list[int] | None = None,
    ) -> F.Stage2Case:
        models = uniform_models(mined, public_rounds[-1])
        return F.build_stage2_case(
            self.tmp_path,
            public_ids=list(public_rounds[-1]),
            mined_ids=list(mined),
            model_verdicts=models,
            public_ids_by_round=[list(public) for public in public_rounds],
            earlier_round_verdicts={model: public_rounds[:-1] for model in models},
            scored_rounds=None if scored_rounds is None else {model: scored_rounds for model in models},
        )

    def regression_case(
        self,
        public_rounds: list[dict[str, list[str]]],
        mined_rounds: list[dict[str, list[str]]],
        verify_checkpoints: list[int],
        *,
        track: str = "public_sharpened",
    ) -> F.Stage2Case:
        mined_ids = list(dict.fromkeys(pid for round_mined in mined_rounds for pid in round_mined))
        final_mined = {pid: mined_rounds[-1].get(pid, list(PASS2)) for pid in mined_ids}
        models = uniform_models(final_mined, public_rounds[-1])
        earlier = [
            {**public_rounds[index], **mined_rounds[index]}
            for index in range(len(public_rounds) - 1)
        ]
        return F.build_stage2_case(
            self.tmp_path,
            public_ids=list(public_rounds[-1]),
            mined_ids=mined_ids,
            model_verdicts=models,
            public_ids_by_round=[list(public) for public in public_rounds],
            earlier_round_verdicts={model: earlier for model in models},
            mined_source_rounds={pid: verify_checkpoints[0] for pid in mined_ids},
            mined_verify_checkpoints={pid: verify_checkpoints for pid in mined_ids},
            mined_tracks={pid: track for pid in mined_ids},
        )

    def test_strict_parent_scoring(self) -> None:
        mined = {
            "M01": list(PASS2),
            "M02": ["PASS", "FAIL"],
            "M03": ["PASS", "PARTIAL"],
            "M04": ["PASS", "UNVERIFIABLE"],
            "M05": ["PASS", "MISSING"],
        }
        report = self.stage2_case(mined).run()
        self.assert_check(report, "S2-1", "PASS")
        model = next(iter(report["diagnostics"]["models"].values()))
        records = {item["parent_id"]: item for item in model["mined_parents"]}
        self.assertEqual(records["M01"]["score"], 1.0)
        self.assertEqual(records["M02"]["score"], 0.0)
        self.assertEqual(records["M03"]["score"], 0.0)
        self.assertIsNone(records["M04"]["score"])
        self.assertIsNone(records["M05"]["score"])
        metrics = F.check_metrics(report, "S2-1")
        self.assertAlmostEqual(metrics["mined"]["effective_rate"], 0.60)
        self.assertAlmostEqual(metrics["mined"]["average"], 1 / 3)

    def test_two_round_overall_diagnostic_only_final_round_decides(self) -> None:
        public_rounds = [parent_verdicts(1, 2), parent_verdicts(4, 4)]
        mined = parent_verdicts(2, 6, "M")
        report = self.overall_case(public_rounds, mined).run()
        self.assert_verdict(report, "PASS")
        self.assert_check(report, "S2-1", "PASS")
        self.assert_check(report, "S2-2", "PASS")
        metrics = F.check_metrics(report, "S2-2")
        # 主锚：固定 SOTA 模型组的末轮 merged 分数
        self.assertAlmostEqual(metrics["sota_final_score"], 0.60)
        self.assertAlmostEqual(metrics["stretch_max"], 0.65)
        self.assertAlmostEqual(metrics["target_max"], 0.75)
        self.assertAlmostEqual(metrics["final_delta"], 0.40)
        self.assertEqual(metrics["final_band"], "STRETCH")
        self.assertEqual(metrics["below_stretch_count"], 2)
        # overall 只作诊断，仍然照实计算
        self.assertAlmostEqual(metrics["public_overall"], 0.75)
        self.assertAlmostEqual(metrics["overall"], 0.55)
        self.assertAlmostEqual(metrics["overall_delta"], 0.20)
        self.assertAlmostEqual(metrics["sota_max"], 0.75)
        self.assertAlmostEqual(metrics["public_final_score"], 1.0)
        self.assertAlmostEqual(metrics["merged_final_score"], 0.60)

    def test_low_sota_has_no_lower_bound(self) -> None:
        cases = (
            (parent_verdicts(2, 5), parent_verdicts(3, 5), 10, 0.30),
            (parent_verdicts(3, 10), parent_verdicts(1, 2), 8, 0.20),
        )
        for earlier_public, final_public, mined_count, expected_sota in cases:
            with self.subTest(expected_sota=expected_sota):
                with tempfile.TemporaryDirectory() as tmp:
                    mined = parent_verdicts(0, mined_count, "M")
                    public_rounds = [earlier_public, final_public]
                    models = uniform_models(mined, final_public)
                    case = F.build_stage2_case(
                        Path(tmp),
                        public_ids=list(final_public),
                        mined_ids=list(mined),
                        model_verdicts=models,
                        public_ids_by_round=[list(public) for public in public_rounds],
                        earlier_round_verdicts={model: [earlier_public] for model in models},
                    )
                    report = case.run()
                    self.assert_verdict(report, "PASS")
                    metrics = F.check_metrics(report, "S2-2")
                    self.assertAlmostEqual(metrics["sota_score"], expected_sota)
                    self.assertGreaterEqual(metrics["overall_delta"] + 1e-12, 0.20)

    def test_final_band_target_uses_final_round_only(self) -> None:
        # 6 个 public 满分 + 6 个 mined 只过 2 个 → merged_final = 8/12
        public_rounds = [parent_verdicts(6, 6), parent_verdicts(6, 6)]
        mined = parent_verdicts(2, 6, "M")
        report = self.overall_case(public_rounds, mined).run()
        self.assert_verdict(report, "PASS")
        metrics = F.check_metrics(report, "S2-2")
        self.assertAlmostEqual(metrics["sota_final_score"], 8 / 12)
        # 8/12=0.667 高于 stretch 0.65，但每个 SOTA 模型都没超过 target 0.75
        self.assertEqual(metrics["final_band"], "TARGET")
        self.assertEqual(metrics["below_stretch_count"], 0)
        self.assertAlmostEqual(metrics["stretch_max"], 0.65)
        self.assertAlmostEqual(metrics["target_max"], 0.75)

    def test_final_band_warning_passes_with_warning(self) -> None:
        # 8 个 public 满分 + 2 个 mined 全挂 → merged_final = 8/10 = 0.80，落在容忍带
        final_public = parent_verdicts(8, 8)
        public_rounds = [final_public, final_public]
        mined = parent_verdicts(0, 2, "M")
        report = self.overall_case(public_rounds, mined).run()
        metrics = F.check_metrics(report, "S2-2")
        self.assertAlmostEqual(metrics["sota_final_score"], 0.80)
        self.assertEqual(metrics["final_band"], "WARNING")
        self.assert_verdict(report, "PASS")
        self.assertEqual(report.get("reason"), "final_score_above_target_within_warning")
        self.assertTrue(F.checks_by_id(report)["S2-2"]["warnings"])

    def test_final_band_above_warning_fails(self) -> None:
        # 10 个 public 满分 + 1 个 mined 全挂 → merged_final = 10/11 > 0.80
        public_rounds = [all_public_pass(), all_public_pass()]
        mined = parent_verdicts(0, 1, "M")
        report = self.overall_case(public_rounds, mined).run()
        self.assert_verdict(report, "FAIL")
        self.assertEqual(report.get("reason"), "final_score_above_warning")
        metrics = F.check_metrics(report, "S2-2")
        self.assertGreater(metrics["sota_final_score"], 0.80)
        self.assertEqual(metrics["final_band"], "FAIL")

    def test_overall_delta_is_ceiling_bounded_diagnostic(self) -> None:
        # 只挖末轮：overall_delta 恒被 public_final/N 封顶，只作诊断
        public_rounds = [all_public_pass(), all_public_pass()]
        mined = parent_verdicts(0, 10, "M")
        report = self.overall_case(public_rounds, mined).run()
        metrics = F.check_metrics(report, "S2-2")
        # merged_final = 10/20 = 0.5；overall = (1.0+0.5)/2 = 0.75
        self.assertAlmostEqual(metrics["overall_delta"], 0.25)
        self.assertEqual(metrics["round_total"], 2)
        self.assertAlmostEqual(metrics["overall_delta_ceiling"], 0.5)
        self.assertLessEqual(
            metrics["overall_delta"], metrics["overall_delta_ceiling"] + 1e-12
        )


    def test_incomplete_public_falls_back_to_low_mined_pass(self) -> None:
        mined = parent_verdicts(2, 5, "M")
        report = self.incomplete_public_case(mined).run()
        self.assert_verdict(report, "PASS")
        self.assertEqual(report.get("acceptance_scope"), "mined_absolute_fallback")
        self.assertFalse(report.get("overall_delta_verified"))
        self.assertFalse(report.get("sota_band_verified"))
        self.assertAlmostEqual(F.check_metrics(report, "S2-2")["mined_average"], 0.40)

    def test_incomplete_public_fallback_at_0_60_fails(self) -> None:
        mined = parent_verdicts(3, 5, "M")
        report = self.incomplete_public_case(mined).run()
        self.assert_verdict(report, "FAIL")
        self.assertEqual(report.get("reason"), "mined_absolute_too_high")
        self.assertFalse(report.get("overall_delta_verified"))
        self.assertFalse(report.get("sota_band_verified"))

    def test_missing_round_uses_final_round_anchor_without_fake_overall(self) -> None:
        # 缺前轮：末轮锚仍可用（主锚不依赖完整轨迹），但 overall 必须是 None，
        # 不能拿已有轮次冒充完整 overall。
        public_rounds = [{"P01": list(PASS2)}, {"P02": list(PASS2)}]
        mined = parent_verdicts(2, 5, "M")
        report = self.overall_case(public_rounds, mined, scored_rounds=[2]).run()
        self.assertEqual(report.get("acceptance_scope"), "final_round")
        self.assertTrue(report.get("sota_band_verified"))
        self.assertFalse(report.get("overall_delta_verified"))
        metrics = F.check_metrics(report, "S2-2")
        self.assertIsNotNone(metrics["sota_final_score"])
        self.assertIsNone(metrics["public_overall"])
        self.assertIsNone(metrics["overall"])
        self.assertIsNone(metrics["overall_delta"])
        self.assertIsNone(metrics["sota_score"])

    def test_missing_final_round_is_insufficient(self) -> None:
        public_rounds = [{"P01": list(PASS2)}, {"P02": list(PASS2)}]
        mined = {"M01": list(FAIL2)}
        report = self.overall_case(public_rounds, mined, scored_rounds=[1]).run()
        self.assert_verdict(report, "INSUFFICIENT_DATA")
        metrics = F.check_metrics(report, "S2-2")
        self.assertIsNone(metrics["public_overall"])
        self.assertIsNone(metrics["overall"])
        self.assertIsNone(metrics["overall_delta"])
        self.assertIsNone(metrics["sota_score"])

    def test_effective_rate_below_0_60_is_insufficient(self) -> None:
        mined_ids = [f"M{i + 1:02d}" for i in range(7)]
        mined = {
            pid: list(UNVERIFIABLE2 if index < 5 else PASS2)
            for index, pid in enumerate(mined_ids)
        }
        report = self.stage2_case(mined).run()
        self.assert_verdict(report, "INSUFFICIENT_DATA")
        self.assert_check(report, "S2-1", "INSUFFICIENT_DATA")
        metrics = F.check_metrics(report, "S2-1")
        self.assertAlmostEqual(metrics["mined"]["effective_rate"], 2 / 7)
        self.assertAlmostEqual(metrics["effective_min"], 0.60)

    def test_missing_mined_scores_is_insufficient(self) -> None:
        mined = {"M01": list(PASS2), "M02": list(FAIL2)}
        report = self.stage2_case(mined, scored_mined_ids=[]).run()
        self.assert_verdict(report, "INSUFFICIENT_DATA")
        self.assert_check(report, "S2-1", "INSUFFICIENT_DATA")
        metrics = F.check_metrics(report, "S2-1")
        self.assertEqual(metrics["mined"]["effective_rate"], 0.0)
        self.assertIn("mined", " ".join(F.checks_by_id(report)["S2-1"].get("errors") or []).lower())

    def test_history_public_fingerprint_mismatch_fails(self) -> None:
        mined = {"M01": list(FAIL2), "M02": list(FAIL2)}
        history = uniform_models(mined)
        for model in history.values():
            model["P01"] = ["PASS", "PASS", "PASS"]
        report = self.stage2_case(mined, history_verdicts=history).run()
        self.assert_verdict(report, "FAIL")
        mismatches = report.get("diagnostics", {}).get("consistency", {}).get("mismatches", [])
        self.assertTrue(
            any("public" in item.get("field", "") and "fingerprint" in item.get("field", "") for item in mismatches),
            msg=json.dumps(mismatches, ensure_ascii=False, indent=2),
        )

    def test_unverifiable_as_half_is_auxiliary_only(self) -> None:
        mined = {
            "M01": list(PASS2),
            "M02": list(PASS2),
            "M03": list(FAIL2),
            "M04": list(UNVERIFIABLE2),
        }
        report = self.stage2_case(mined).run()
        self.assert_check(report, "S2-1", "PASS")
        main = F.check_metrics(report, "S2-1")["mined"]
        self.assertAlmostEqual(main["average"], 2 / 3)
        metrics = F.check_metrics(report, "S2-3")
        self.assertTrue(metrics["auxiliary_only"])
        self.assertAlmostEqual(metrics["unverifiable_sensitivity"], 0.5)
        self.assertAlmostEqual(metrics["mined_average"], 0.625)
        self.assertAlmostEqual(metrics["delta"], 0.375)

    def test_stage2_report_excludes_legacy_statistics(self) -> None:
        report = self.stage2_case({"M01": list(FAIL2)}).run()
        forbidden = ("bootstrap", "ci_lower", "ci_upper", "std", "loo", "leave_one_out")

        def walk(value: Any) -> list[str]:
            if isinstance(value, dict):
                found = []
                for key, item in value.items():
                    lowered = str(key).lower()
                    if any(token in lowered for token in forbidden):
                        found.append(str(key))
                    found.extend(walk(item))
                return found
            if isinstance(value, list):
                return [key for item in value for key in walk(item)]
            return []

        self.assertEqual(walk(report), [])


class CliTests(GateTestBase):
    def run_cli(self, *args: str) -> tuple[subprocess.CompletedProcess[str], dict[str, Any]]:
        command = [sys.executable, str(PROJECT_DIR / "scripts" / "mining_gate.py"), *args]
        completed = subprocess.run(
            command, cwd=PROJECT_DIR, capture_output=True, text=True, timeout=300, check=False
        )
        try:
            payload = json.loads(completed.stdout)
        except json.JSONDecodeError:
            self.fail(
                f"stdout 不是 JSON：{completed.stdout[:2000]}\nstderr={completed.stderr[:2000]}"
            )
        return completed, payload

    def stage1_args(self, case: F.Stage1Case) -> list[str]:
        return [
            "stage1",
            "--task", "T013",
            "--group", "7组",
            "--mined", str(case.mined),
            "--dataset-root", str(case.root),
            "--suggestions", str(case.root / "挖掘评分点_逐题建议_20261026.md"),
        ]

    def test_audit_empty_dataset_has_no_passing_verdict(self) -> None:
        for root in (self.tmp_path, self.tmp_path / "missing"):
            with self.subTest(root=root):
                completed, payload = self.run_cli("audit", "--all-tasks", "--dataset-root", str(root))
                self.assertEqual(completed.returncode, 2)
                self.assert_verdict(payload, "INSUFFICIENT_DATA")

    def test_audit_requires_an_explicit_scope(self) -> None:
        completed, payload = self.run_cli("audit", "--dataset-root", str(self.tmp_path))
        self.assertEqual(completed.returncode, 1)
        self.assert_check(payload, "CLI_USAGE", "FAIL")

    def test_audit_reports_empty_rounds_as_a_blocker(self) -> None:
        F.write_json(self.tmp_path / "分工包" / "7组" / "提交" / "T013.score.json", {"rounds": []})
        completed, payload = self.run_cli(
            "audit", "--task", "T013", "--group", "7组", "--dataset-root", str(self.tmp_path)
        )
        self.assertEqual(completed.returncode, 1)
        self.assertEqual(payload["diagnostics"]["severity"], "BLOCKER")
        self.assertEqual(payload["diagnostics"]["reasons"], ["no_rounds"])

    def test_cli_json_and_pass_exit_zero(self) -> None:
        case = F.build_stage1_case(self.tmp_path, parents=make_mined_parents(9))
        completed, payload = self.run_cli(*self.stage1_args(case))
        self.assertEqual(completed.returncode, 0, msg=completed.stderr)
        self.assertEqual(payload["verdict"], "PASS")
        self.assertEqual(payload["exit_code"], 0)
        self.assertEqual(payload["schema_version"], "mining-gate/v1")

    def test_cli_json_and_fail_exit_one(self) -> None:
        parents = make_mined_parents(9)
        parents[0]["would_fail"] = {"evidence_refs": []}
        case = F.build_stage1_case(self.tmp_path, parents=parents)
        completed, payload = self.run_cli(*self.stage1_args(case))
        self.assertEqual(completed.returncode, 1, msg=completed.stderr)
        self.assertEqual(payload["verdict"], "FAIL")
        self.assertEqual(payload["exit_code"], 1)
        self.assertEqual(F.check_status(payload, "S1-3"), "FAIL")

    def test_cli_json_and_insufficient_exit_two(self) -> None:
        mined_ids = [f"M{i + 1:02d}" for i in range(7)]
        mined = {
            pid: list(UNVERIFIABLE2 if index < 5 else PASS2)
            for index, pid in enumerate(mined_ids)
        }
        case = F.build_stage2_case(
            self.tmp_path,
            public_ids=PUBLIC_IDS,
            mined_ids=mined_ids,
            model_verdicts=uniform_models(mined),
        )
        completed, payload = self.run_cli(
            "stage2",
            "--task", "T999",
            "--group", "7组",
            "--score-current", str(case.current),
            "--mined", str(case.mined),
            "--dataset-root", str(case.root),
        )
        self.assertEqual(completed.returncode, 2, msg=completed.stderr)
        self.assertEqual(payload["verdict"], "INSUFFICIENT_DATA")
        self.assertEqual(payload["exit_code"], 2)

    def test_cli_judges_on_final_round_not_last_round_delta(self) -> None:
        public_rounds = [parent_verdicts(7, 10), parent_verdicts(4, 5)]
        mined = parent_verdicts(3, 5, "M")
        models = uniform_models(mined, public_rounds[-1])
        case = F.build_stage2_case(
            self.tmp_path,
            public_ids=list(public_rounds[-1]),
            mined_ids=list(mined),
            model_verdicts=models,
            public_ids_by_round=[list(public) for public in public_rounds],
            earlier_round_verdicts={model: public_rounds[:-1] for model in models},
        )
        completed, payload = self.run_cli(
            "stage2",
            "--task", "T999",
            "--group", "7组",
            "--score-current", str(case.current),
            "--mined", str(case.mined),
            "--dataset-root", str(case.root),
        )
        # 末轮 merged=0.70 落在目标带内 → PASS（旧实现会因 overall_delta=0.05
        # 误报 FAIL/need_more_mined，这个用例就是那个回归的守门测试）
        self.assertEqual(completed.returncode, 0, msg=completed.stdout + completed.stderr)
        self.assert_verdict(payload, "PASS")
        metrics = F.check_metrics(payload, "S2-2")
        self.assertAlmostEqual(metrics["sota_final_score"], 0.70)
        self.assertAlmostEqual(metrics["sota_public_final"], 0.80)
        self.assertAlmostEqual(metrics["final_delta"], 0.10)
        self.assertEqual(metrics["final_band"], "TARGET")
        # overall 仍照实计算，只是不再决定判定
        self.assertAlmostEqual(metrics["overall_delta"], 0.05)
        self.assertLessEqual(
            metrics["overall_delta"], metrics["overall_delta_ceiling"] + 1e-12
        )
        self.assertEqual(len(payload["diagnostics"]["models"]["gpt5.6"]["round_scores"]), 2)


class FinalAnchorGuardTests(GateTestBase):
    """新主锚的守门测试：权重稀释、SOTA 固定、伪造证据、replay 拦截。"""

    def test_weight_cannot_lift_overall_delta_above_ceiling(self) -> None:
        """只挖末轮时 overall_delta 恒被 public_final/N 封顶。

        这是旧口径 `overall_delta>=0.10` 对多轮题不可达的根因：
        无论把 mined 父项的权重加到多大，overall_delta 都越不过
        public_final/N。这里用真实链路（mined spec 里的 weight）验证，
        而不是手算。
        """
        ceilings = []
        for weight in (1, 5, 50, 1000):
            case = F.build_stage2_case(
                self.tmp_path / f"w{weight}",
                public_ids=list(PUBLIC_IDS),
                mined_ids=["M01"],
                model_verdicts={
                    model: {**all_public_pass(), "M01": list(FAIL2)}
                    for model in F.MODELS
                },
            )
            # 把夹具里的 weight 改写成目标值（夹具默认 1）
            spec = json.loads(case.mined.read_text(encoding="utf-8"))
            for round_doc in spec["rounds"]:
                for parent in round_doc["hidden_parents"]:
                    parent["weight"] = weight
            case = F.build_stage2_case(
                self.tmp_path / f"w{weight}",
                public_ids=list(PUBLIC_IDS),
                mined_ids=["M01"],
                model_verdicts={
                    model: {**all_public_pass(), "M01": list(FAIL2)}
                    for model in F.MODELS
                },
            )
            spec = json.loads(case.mined.read_text(encoding="utf-8"))
            for round_doc in spec["rounds"]:
                for parent in round_doc["hidden_parents"]:
                    parent["weight"] = weight
            case.mined.write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")

            report = case.run()
            metrics = F.check_metrics(report, "S2-2")
            ceilings.append(metrics["overall_delta_ceiling"])
            # 核心断言：权重再大也越不过天花板
            self.assertLessEqual(
                metrics["overall_delta"],
                metrics["overall_delta_ceiling"] + 1e-12,
                msg=f"weight={weight} 的 overall_delta 越过了天花板",
            )
            # 判定看的是末轮分与难度带，权重只影响末轮分本身
            self.assertIn(metrics["final_band"], {"STRETCH", "TARGET", "WARNING", "FAIL"})
            self.assertIsNotNone(metrics["sota_final_score"])

    def test_weight_dilution_reduces_final_score_monotonically(self) -> None:
        """权重越大，末轮 merged 分越低（证明加权确实起作用，只是封顶在 overall 上）。"""
        scores = []
        for weight in (1, 10, 100):
            records = [
                parent_measurement({"parent_id": pid, "atoms": [{"verdict": "PASS"}, {"verdict": "PASS"}]}, 1.0)
                for pid in PUBLIC_IDS
            ]
            records.append(
                parent_measurement(
                    {"parent_id": "M01", "atoms": [{"verdict": "FAIL"}, {"verdict": "FAIL"}]},
                    float(weight),
                )
            )
            scores.append(weighted_summary(records)["average"])
        self.assertGreater(scores[0], scores[1])
        self.assertGreater(scores[1], scores[2])

    def test_sota_set_is_fixed_and_not_chosen_by_scores(self) -> None:
        """SOTA 必须是配置里的固定模型组，不能按分数挑第一名。

        旧实现按 merged overall 取 max，加 mined 点会改变 overall 从而换裁判；
        这里让 opus5.5 与 opus5 得分不同，断言锚仍然取两者的等权平均。
        """
        public = parent_verdicts(10, 10)
        mined = parent_verdicts(0, 4, "M")
        model_verdicts = {}
        for model in F.MODELS:
            model_verdicts[model] = {**public, **mined}
        # 让 opus5 在末轮多挂一个点，制造 SOTA 分差
        model_verdicts["opus5"]["M01"] = list(PASS2)
        case = F.build_stage2_case(
            self.tmp_path,
            public_ids=list(public),
            mined_ids=list(mined),
            model_verdicts=model_verdicts,
        )
        report = case.run()
        metrics = F.check_metrics(report, "S2-2")
        self.assertEqual(metrics["sota_models_requested"], ["opus5.5", "opus5"])
        self.assertEqual(sorted(metrics["sota_models_used"]), ["opus5", "opus5.5"])
        per = metrics["sota_per_model"]
        expected = (
            per["opus5.5"]["merged_final_score"] + per["opus5"]["merged_final_score"]
        ) / 2
        self.assertAlmostEqual(metrics["sota_final_score"], expected)

    def test_only_one_of_two_required_models_measured_is_insufficient(self) -> None:
        case = F.build_stage2_case(
            self.tmp_path,
            public_ids=PUBLIC_IDS,
            mined_ids=["M01"],
            model_verdicts={"opus5": {**all_public_pass(), "M01": list(FAIL2)}},
        )
        report = case.run()
        self.assert_verdict(report, "INSUFFICIENT_DATA")
        self.assertEqual(report["reason"], "too_few_sota_models_measured")
        self.assertFalse(report["sota_band_verified"])

    def test_sota_set_missing_models_is_insufficient(self) -> None:
        """SOTA 模型组不在结果里时必须 INSUFFICIENT_DATA，不能退回“取最高分”。"""
        case = F.build_stage2_case(
            self.tmp_path,
            public_ids=list(PUBLIC_IDS),
            mined_ids=["M01"],
            model_verdicts={
                "gpt5.6": {**all_public_pass(), "M01": list(FAIL2)},
                "kimik3": {**all_public_pass(), "M01": list(FAIL2)},
            },
        )
        report = case.run()
        self.assert_verdict(report, "INSUFFICIENT_DATA")
        self.assertEqual(report.get("reason"), "sota_models_unavailable")


class EvidenceGuardTests(GateTestBase):
    """S1-3 必须把 would_fail 的 file+quote 拿到真实文件里核对。"""

    def test_fabricated_quote_fails_structure_check(self) -> None:
        parents = make_mined_parents(3)
        # 引用一个真实存在的文件，但引文是编造的
        real = self.tmp_path / "real_source.html"
        real.write_text("<html><body>真实内容在这里</body></html>", encoding="utf-8")
        for parent in parents:
            parent["would_fail"] = {
                "evidence_refs": [{"file": str(real), "quote": "这句话根本不存在"}]
            }
        report = F.build_stage1_case(self.tmp_path / "fake_quote", parents=parents).run()
        self.assert_verdict(report, "FAIL")
        self.assert_check(report, "S1-3", "FAIL")
        metrics = F.check_metrics(report, "S1-3")
        self.assertFalse(metrics["evidence_verified"])
        self.assertEqual(metrics["verified_refs"], 0)

    def test_nonexistent_file_fails_structure_check(self) -> None:
        parents = make_mined_parents(2)
        for parent in parents:
            parent["would_fail"] = {
                "evidence_refs": [
                    {"file": str(self.tmp_path / "nope" / "missing.html"), "quote": "任意"}
                ]
            }
        report = F.build_stage1_case(self.tmp_path / "missing_file", parents=parents).run()
        self.assert_verdict(report, "FAIL")
        self.assert_check(report, "S1-3", "FAIL")

    def test_verified_quote_passes_structure_check(self) -> None:
        parents = make_mined_parents(2)
        real = self.tmp_path / "ok_source.html"
        real.write_text(
            "<html>\n<!-- would_fail: M01 的反例引文 -->\n<!-- would_fail: M02 的反例引文 -->\n</html>",
            encoding="utf-8",
        )
        report = F.build_stage1_case(self.tmp_path / "ok", parents=parents).run()
        self.assert_verdict(report, "PASS")
        metrics = F.check_metrics(report, "S1-3")
        self.assertTrue(metrics["evidence_verified"])
        self.assertGreater(metrics["verified_refs"], 0)


class ReplayGuardTests(GateTestBase):
    """回放/代理输入不得产生生产裁决。"""

    def test_replay_marked_score_is_insufficient(self) -> None:
        case = self.stage2_case({"M01": list(FAIL2), "M02": list(FAIL2)})
        payload = json.loads(case.current.read_text(encoding="utf-8"))
        payload["replay_only"] = True
        case.current.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        report = case.run()
        self.assert_verdict(report, "INSUFFICIENT_DATA")
        self.assertEqual(report.get("reason"), "replay_only_input")
        self.assertTrue(report["provenance"]["replay_only"])

    def test_replay_marked_decomposition_is_insufficient(self) -> None:
        case = self.stage2_case(parent_verdicts(0, 6, "M"))
        self.assert_verdict(case.run(), "PASS")
        path = Path(json.loads(case.current.read_text(encoding="utf-8"))["decomposition_file"])
        F.write_json(path, {**json.loads(path.read_text(encoding="utf-8")), "source": "proxy"})
        report = case.run()
        self.assert_verdict(report, "INSUFFICIENT_DATA")
        self.assertEqual(report["reason"], "replay_only_input")
        self.assertTrue(report["provenance"]["replay_only"])

    def test_production_acceptance_false_is_insufficient(self) -> None:
        case = self.stage2_case({"M01": list(FAIL2), "M02": list(FAIL2)})
        payload = json.loads(case.current.read_text(encoding="utf-8"))
        payload["production_acceptance"] = False
        case.current.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        report = case.run()
        self.assert_verdict(report, "INSUFFICIENT_DATA")
        self.assertEqual(report.get("reason"), "replay_only_input")



class SotaCountRuleTests(GateTestBase):
    """SOTA 按『个数』判定：至少 2 个模型各自 <= 0.65，而不是看平均分。"""

    def _case(self, name, sota_scores, *, public_ids=None, mined_ids=None):
        """sota_scores: {model: 末轮应得的 merged 分}，用 public/mined 配比凑出来。"""
        ids = public_ids or [f"P{i + 1:02d}" for i in range(10)]
        mined = mined_ids or ["M01"]
        model_verdicts = {}
        for model in F.MODELS:
            verdicts = {pid: list(PASS2) for pid in ids}
            # 每个模型挂不同数量的 mined 点，制造不同末轮分
            verdicts.update({pid: list(FAIL2) for pid in mined})
            model_verdicts[model] = verdicts
        return F.build_stage2_case(
            self.tmp_path / name,
            public_ids=list(ids),
            mined_ids=list(mined),
            model_verdicts=model_verdicts,
        )

    def test_two_of_two_below_stretch_is_stretch(self) -> None:
        # 10 public + 6 mined 全挂 → 10/16 = 0.625，两个模型都 <=0.65
        ids = [f"P{i + 1:02d}" for i in range(10)]
        mined = [f"M{i + 1:02d}" for i in range(6)]
        report = self._case("s2", None, public_ids=ids, mined_ids=mined).run()
        metrics = F.check_metrics(report, "S2-2")
        self.assertAlmostEqual(metrics["sota_final_score"], 10 / 16)
        self.assertEqual(metrics["below_stretch_count"], 2)
        self.assertEqual(metrics["final_band"], "STRETCH")
        self.assert_verdict(report, "PASS")

    def test_only_one_below_stretch_falls_back_to_target(self) -> None:
        # 构造一个模型 <=0.65、另一个 0.667：不能算 STRETCH
        ids = [f"P{i + 1:02d}" for i in range(10)]
        mined = [f"M{i + 1:02d}" for i in range(6)]
        case = self._case("s1", None, public_ids=ids, mined_ids=mined)
        payload = json.loads(case.current.read_text(encoding="utf-8"))
        last = payload["rounds"][-1]
        # 给 opus5.5 多一个 PASS，让它脱离 stretch 带
        for parent in last["models"]["opus5.5"]["parents"]:
            if parent["parent_id"] == "M01":
                parent["atoms"] = [{"verdict": "PASS"}, {"verdict": "PASS"}]
        case.current.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        report = case.run()
        metrics = F.check_metrics(report, "S2-2")
        per = metrics["sota_per_model_final"]
        self.assertEqual(metrics["below_stretch_count"], 1)
        self.assertEqual(metrics["final_band"], "TARGET")
        self.assertEqual(report.get("reason"), "stretch_not_reached")
        self.assertTrue(all(v <= 0.75 + 1e-9 for v in per.values()))

    def test_mean_cannot_mask_one_high_model(self) -> None:
        """平均分会骗人：0.40 与 1.00 的平均是 0.70 < 0.75，但只有 1 个达标。"""
        from mining_module.gate_stats import final_band

        band = final_band(
            {"opus5.5": 1.00, "opus5": 0.40},
            required_below=2,
            stretch_max=0.65,
            target_max=0.75,
            warning_max=0.80,
        )
        self.assertEqual(band["mean_score"], 0.70)
        self.assertLess(band["mean_score"], 0.75)
        self.assertEqual(band["below_stretch_count"], 1)
        self.assertEqual(band["band"], "FAIL")
        self.assertEqual(band["above_warning"], ["opus5.5"])

    def test_stretch_band_counts_correctly(self) -> None:
        from mining_module.gate_stats import final_band

        band = final_band(
            {"opus5.5": 0.70, "opus5": 0.60},
            required_below=2,
            stretch_max=0.65,
            target_max=0.75,
            warning_max=0.80,
        )
        self.assertEqual(band["below_stretch"], ["opus5"])
        self.assertEqual(band["below_stretch_count"], 1)
        self.assertEqual(band["band"], "TARGET")

    def test_required_below_must_not_exceed_model_count(self) -> None:
        from mining_module import gate_config

        with self.assertRaises(gate_config.ConfigError):
            gate_config.load_config(
                None, {"sota_models": ["opus5"], "sota_required_below": 2}
            )

    def test_thresholds_must_be_ordered(self) -> None:
        from mining_module import gate_config

        with self.assertRaises(gate_config.ConfigError):
            gate_config.load_config(
                None, {"stretch_max": 0.80, "target_max": 0.70, "warning_max": 0.90}
            )


class CoverageRequirementTests(GateTestBase):
    """min_mined_parents：每题必须真的挖过，不能因为本来就难而免检。"""

    def test_no_mined_spec_is_insufficient(self) -> None:
        case = F.build_stage2_case(
            self.tmp_path,
            public_ids=list(PUBLIC_IDS),
            mined_ids=[],
            model_verdicts={m: all_public_pass() for m in F.MODELS},
        )
        report = case.run()
        self.assert_verdict(report, "INSUFFICIENT_DATA")
        self.assertIn(
            report.get("reason"),
            {"mined_spec_has_no_valid_parent_id", "mined_coverage_below_minimum"},
        )

    def test_min_mined_parents_configurable(self) -> None:
        from mining_module import gate_config

        config = gate_config.load_config(None, {"min_mined_parents": 3})
        self.assertEqual(config["min_mined_parents"], 3)



class AuditCoverageTests(GateTestBase):
    """评分点有效性体检：分数必须建立在足够的判定覆盖上。"""

    def test_low_coverage_final_round_is_blocker(self) -> None:
        from mining_module.gate_audit import audit_task

        doc = {
            "rounds": [
                {
                    "round": 1,
                    "models": {
                        "opus5.5": {
                            "round_status": "scored",
                            "parents": [
                                {"parent_id": "P01", "weight": 1,
                                 "atoms": [{"verdict": "PASS"}, {"verdict": "PASS"}]},
                                {"parent_id": "P02", "weight": 1,
                                 "atoms": [{"verdict": "UNVERIFIABLE"}]},
                                {"parent_id": "P03", "weight": 1,
                                 "atoms": [{"verdict": "UNVERIFIABLE"}]},
                            ],
                        },
                        "opus5": {
                            "round_status": "scored",
                            "parents": [
                                {"parent_id": "P01", "weight": 1,
                                 "atoms": [{"verdict": "PASS"}, {"verdict": "PASS"}]},
                                {"parent_id": "P02", "weight": 1,
                                 "atoms": [{"verdict": "UNVERIFIABLE"}]},
                                {"parent_id": "P03", "weight": 1,
                                 "atoms": [{"verdict": "UNVERIFIABLE"}]},
                            ],
                        },
                    },
                }
            ]
        }
        report = audit_task(doc, ["opus5.5", "opus5"])
        self.assertEqual(report["severity"], "BLOCKER")
        self.assertAlmostEqual(report["final_effective_rate"], 1 / 3)
        self.assertEqual(report["next_action"], "complete_atomic_judgement")
        self.assertFalse(report["usable_for_mining"])

    def test_not_run_final_round_needs_rerun_not_rescore(self) -> None:
        from mining_module.gate_audit import audit_task

        doc = {
            "rounds": [
                {
                    "round": 10,
                    "models": {
                        "opus5.5": {"round_status": "not_run", "parents": []},
                        "opus5": {"round_status": "not_run", "parents": []},
                    },
                }
            ]
        }
        report = audit_task(doc, ["opus5.5", "opus5"])
        self.assertEqual(report["severity"], "BLOCKER")
        self.assertEqual(report["next_action"], "rerun_final_round")
        self.assertIn("final_round_not_run", report["reasons"])

    def test_unverifiable_final_round_needs_rubric_fix(self) -> None:
        from mining_module.gate_audit import audit_task

        doc = {
            "rounds": [
                {
                    "round": 10,
                    "models": {
                        "opus5.5": {
                            "round_status": "unverifiable",
                            "parents": [
                                {"parent_id": "P01", "weight": 1,
                                 "atoms": [{"verdict": "UNVERIFIABLE"}]}
                            ],
                        },
                        "opus5": {
                            "round_status": "unverifiable",
                            "parents": [
                                {"parent_id": "P01", "weight": 1,
                                 "atoms": [{"verdict": "UNVERIFIABLE"}]}
                            ],
                        },
                    },
                }
            ]
        }
        report = audit_task(doc, ["opus5.5", "opus5"])
        self.assertEqual(report["severity"], "BLOCKER")
        self.assertEqual(report["next_action"], "fix_rubric_or_evidence_then_rerun")

    def test_full_coverage_is_ok(self) -> None:
        from mining_module.gate_audit import audit_task

        ok_parents = [
            {"parent_id": f"P{i:02d}", "weight": 1,
             "atoms": [{"verdict": "PASS"}, {"verdict": "FAIL"}]}
            for i in range(1, 5)
        ]
        doc = {
            "rounds": [
                {"round": r, "models": {
                    "opus5.5": {"round_status": "scored", "parents": ok_parents},
                    "opus5": {"round_status": "scored", "parents": ok_parents},
                }}
                for r in (1, 2)
            ]
        }
        report = audit_task(doc, ["opus5.5", "opus5"])
        self.assertEqual(report["severity"], "OK")
        self.assertTrue(report["usable_for_mining"])
        self.assertIsNone(report["next_action"])
        self.assertAlmostEqual(report["final_effective_rate"], 1.0)

    def test_audit_cli_single_task(self) -> None:
        from mining_module import gate_audit

        self.assertTrue(hasattr(gate_audit, "audit_dataset"))



if __name__ == "__main__":
    unittest.main(verbosity=2)

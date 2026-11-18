"""judge_drift 单元测试（合成数据，零网络零API零凭据）。

覆盖 v1.1 四条统计修复（R14-06/07/08 + confound 字段）：
  1. 噪声锚口径对齐：单票零假设 p̂=噪声锚/2，噪声翻倍可检出；
  2. pass 率指标任务内分层（CMH）：任务组成变化不触发假 DRIFT；
  3. 锚点为分析单位：同锚 r1/r2 双翻计一票（独立性）；
  4. confound 字段：endpoint_sha256/reasoning_effort 采集比对，
     evaluator_code_sha256 不可得标 not_collected。

运行：
    python3 -I test_judge_drift.py        # unittest
    # 或 pytest -q
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import judge_drift as jd


def make_workspace(tmp, name="out1", verdicts=(("PASS", "PASS"),), model="judge-a",
                   prompt="aa", started="2026-11-01T00:00:00+00:00", endpoint="ep1",
                   effort="high", task="T1", parent="C1"):
    """Write a synthetic parent with the given (r1, r2) verdict pairs."""
    root = Path(tmp)
    slots_dir = root / name / task / parent / "att" / "slots"
    slots_dir.mkdir(parents=True, exist_ok=True)
    for idx, (v1, v2) in enumerate(verdicts, start=1):
        for rnd, verdict in ((1, v1), (2, v2)):
            (slots_dir / ("%04d-r%d.json" % (idx, rnd))).write_text(json.dumps({
                "atom_id": "%s.x.%s.a%02d" % (task, parent, idx), "case_id": "case-1",
                "scenario_id": "s%d" % idx, "repeat": rnd, "verdict": verdict,
                "judgment_completed": True,
                "process": "judgment-%04d-r%d-a1-process.json" % (idx, rnd),
            }), encoding="utf-8")
            inv_dir = (root / name / task / parent / "att" / "invocations"
                       / ("u%d-%d" % (idx, rnd)))
            inv_dir.mkdir(parents=True, exist_ok=True)
            (inv_dir / "process.json").write_text(json.dumps({
                "name": "judgment-%04d-r%d-a1" % (idx, rnd), "model": model,
                "actual_model": model, "started_at": started,
                "prompt_sha256": prompt, "endpoint_sha256": endpoint,
                "reasoning_effort": effort}), encoding="utf-8")
    return root / name


def make_gp(tmp, name="out1", judge="judge-a", task="T1", parent="C1", filename=None):
    root = Path(tmp)
    gp = root / (filename or ("gp-%s.json" % name))
    gp.write_text(json.dumps({"parent_records": [{
        "status": "COMPLETED", "output": str(root / name), "task": task,
        "parent_id": parent, "selected_attempt": "att", "judge": judge,
    }]}), encoding="utf-8")
    return gp


def make_multi_gp(tmp, entries, filename="gp-multi.json"):
    """entries: list of (workspace_name, task, parent, judge)."""
    root = Path(tmp)
    gp = root / filename
    gp.write_text(json.dumps({"parent_records": [
        {"status": "COMPLETED", "output": str(root / name), "task": task,
         "parent_id": parent, "selected_attempt": "att", "judge": judge}
        for (name, task, parent, judge) in entries]}), encoding="utf-8")
    return gp


def baseline_with_anchors(gp, root):
    base = jd.build_baseline(gp, root)
    base["anchors"] = jd.anchor_table(
        jd.collect_pairs(jd.read_json(gp)["parent_records"], root)[0])
    return base


def row_of(report, metric):
    return next(r for r in report["metrics"] if r["metric"] == metric)


class StatsTests(unittest.TestCase):
    def test_wilson_bounds_bracket_point_estimate(self):
        lo, hi = jd.wilson_interval(935, 975)
        self.assertLessEqual(lo, 935 / 975)
        self.assertGreaterEqual(hi, 935 / 975)

    def test_two_proportion_identical_is_one(self):
        _, p = jd.two_proportion_z(50, 100, 50, 100)
        self.assertAlmostEqual(p, 1.0)

    def test_two_proportion_shift_detected(self):
        _, p = jd.two_proportion_z(90, 100, 70, 100)
        self.assertLess(p, 0.01)

    def test_binomial_tail_significant_flips(self):
        # 20/200 flips vs 4.1% noise anchor
        self.assertLess(jd.binomial_tail_ge(20, 200, 0.041), 0.05)
        # 8/200 flips is within noise
        self.assertGreater(jd.binomial_tail_ge(8, 200, 0.041), 0.05)

    def test_cmh_identical_strata_is_one(self):
        _, p = jd.cmh_stratified_z([(80, 100, 80, 100), (20, 100, 20, 100)])
        self.assertAlmostEqual(p, 1.0)

    def test_cmh_task_mix_shift_with_stable_rates_not_flagged(self):
        # two tasks with wildly different pass rates, identical before/after:
        # a pooled z-test on (200/400 vs 160/200) screams drift; CMH must not
        _, pooled_p = jd.two_proportion_z(200, 400, 160, 200)
        self.assertLess(pooled_p, 0.01)  # the old pooled false alarm
        _, p = jd.cmh_stratified_z([(160, 200, 160, 200), (40, 200, 40, 200)])
        self.assertGreater(p, 0.5)

    def test_cmh_within_task_shift_detected(self):
        _, p = jd.cmh_stratified_z([(160, 200, 120, 200), (40, 200, 40, 200)])
        self.assertLess(p, 0.01)

    def test_single_vote_noise_rate_derivation_and_v1_fallback(self):
        # v1.1 baseline carries p_hat = anchor/2; old v1 baselines (no field)
        # fall back to disagreement_rate/2
        block = jd.noise_anchor_block(
            [{"r1": {"verdict": "PASS"}, "r2": {"verdict": "PASS"}}] * 90 +
            [{"r1": {"verdict": "PASS"}, "r2": {"verdict": "UNKNOWN"}}] * 10)
        self.assertEqual(block["disagreement_rate"], 0.1)
        self.assertEqual(block["single_vote_noise_rate"], 0.05)
        self.assertEqual(jd.single_vote_noise_rate(block), 0.05)
        v1_block = {"definition": "x", "disagreement_rate": 0.1}
        self.assertEqual(jd.single_vote_noise_rate(v1_block), 0.05)


class BaselineTests(unittest.TestCase):
    def test_baseline_counts_and_noise_anchor(self):
        with tempfile.TemporaryDirectory() as tmp:
            verdicts = (("PASS", "PASS"),) * 8 + (("PASS", "UNKNOWN"),) * 1 + \
                       (("FAIL", "FAIL"),) * 1
            make_workspace(tmp, verdicts=verdicts)
            gp = make_gp(tmp)
            base = jd.build_baseline(gp, tmp)
            self.assertEqual(base["pair_stats"]["pairs"], 10)
            self.assertEqual(base["pair_stats"]["mix"]["PASS/PASS"], 8)
            self.assertEqual(base["pair_stats"]["mix"]["PASS/UNKNOWN"], 1)
            self.assertEqual(base["pair_stats"]["mix"]["FAIL/FAIL"], 1)
            self.assertAlmostEqual(base["pair_stats"]["agreement_rate"], 0.9)
            self.assertAlmostEqual(base["noise_anchor"]["disagreement_rate"], 0.1)
            self.assertEqual(len(base["temporal_cohorts"]), 3)
            # anchors carry one row per pair with prompt sha for confound checks
            self.assertEqual(len(jd.anchor_table(
                jd.collect_pairs(jd.read_json(gp)["parent_records"], tmp)[0])), 10)

    def test_noise_anchor_stratified_block(self):
        with tempfile.TemporaryDirectory() as tmp:
            # 8 PP + 1 (P,U) + 1 FF: decisive layer has 9 pairs, 0 disagreements;
            # pooled disagreement 10%, UU share 0, unknown-involving 1
            verdicts = (("PASS", "PASS"),) * 8 + (("PASS", "UNKNOWN"),) * 1 + \
                       (("FAIL", "FAIL"),) * 1
            make_workspace(tmp, verdicts=verdicts)
            base = jd.build_baseline(make_gp(tmp), tmp)
            strat = base["noise_anchor"]["stratified"]
            self.assertEqual(strat["both_decisive_pairs"], 9)
            self.assertEqual(strat["both_decisive_disagreement_rate"], 0.0)
            self.assertEqual(strat["uu_share_of_pairs"], 0.0)
            self.assertEqual(strat["unknown_involving_pairs"], 1)

    def test_anchor_table_confound_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            make_workspace(tmp, verdicts=(("PASS", "PASS"),))
            gp = make_gp(tmp)
            table = jd.anchor_table(
                jd.collect_pairs(jd.read_json(gp)["parent_records"], tmp)[0])
            self.assertEqual(table[0]["endpoint_sha256"], "ep1")
            self.assertEqual(table[0]["reasoning_effort"], "high")
            # evaluator code sha is absent from process.json in this corpus:
            # must surface explicitly instead of silently comparing None
            self.assertEqual(table[0]["evaluator_code_sha256"], "not_collected")

    def test_incomplete_slots_and_noncompleted_parents_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            make_workspace(tmp, verdicts=(("PASS", "PASS"),))
            gp = make_gp(tmp)
            data = json.load(open(gp))
            data["parent_records"][0]["status"] = "ERROR"
            gp2 = Path(tmp) / "gp2.json"
            gp2.write_text(json.dumps(data), encoding="utf-8")
            with self.assertRaises(ValueError):
                jd.build_baseline(gp2, tmp)  # zero pairs must fail loudly


class CompareTests(unittest.TestCase):
    def _baseline(self, tmp):
        verdicts = (("PASS", "PASS"),) * 90 + (("PASS", "FAIL"),) * 10
        make_workspace(tmp, verdicts=verdicts, prompt="aa")
        gp = make_gp(tmp)
        return baseline_with_anchors(gp, tmp), gp

    def test_self_comparison_is_ok(self):
        with tempfile.TemporaryDirectory() as tmp:
            base, gp = self._baseline(tmp)
            report = jd.compare(base, gp, tmp)
            self.assertEqual(report["worst_status"], "OK")

    def test_pass_rate_drift_detected(self):
        with tempfile.TemporaryDirectory() as tmp:
            base, _ = self._baseline(tmp)
            # same anchors, but only 60% PASS now (was 95%)
            verdicts = (("PASS", "PASS"),) * 60 + (("UNKNOWN", "UNKNOWN"),) * 40
            make_workspace(tmp, name="out2", verdicts=verdicts, prompt="aa")
            gp2 = make_gp(tmp, name="out2")
            report = jd.compare(base, gp2, tmp)
            drift_rows = [r for r in report["metrics"]
                          if r["status"] == "DRIFT" and r.get("decision", True)]
            self.assertTrue(drift_rows, report["metrics"])
            self.assertEqual(report["worst_status"], "DRIFT")

    def test_anchor_flips_flagged_when_above_noise(self):
        with tempfile.TemporaryDirectory() as tmp:
            base, _ = self._baseline(tmp)  # noise anchor = 10% disagreement
            # 60 PP anchors stay, 40 anchors flip both rounds to UNKNOWN
            verdicts = (("PASS", "PASS"),) * 60 + (("UNKNOWN", "UNKNOWN"),) * 40
            make_workspace(tmp, name="out3", verdicts=verdicts, prompt="aa")
            gp3 = make_gp(tmp, name="out3")
            report = jd.compare(base, gp3, tmp)
            flip_row = row_of(report, "anchor_flip_rate_vs_noise_anchor")
            # anchor-level units: 40 flipped anchors (not 80 flipped votes)
            self.assertEqual(flip_row["matched_anchors"], 100)
            self.assertEqual(flip_row["flips"], 40)
            self.assertIn(flip_row["status"], ("WARN", "DRIFT"))
            self.assertEqual(len(report["anchor_flips"]), 40)
            vote_row = row_of(report, "anchor_flip_rate_per_vote_vs_single_vote_noise")
            self.assertEqual(vote_row["matched_votes"], 200)
            self.assertEqual(vote_row["flips"], 80)

    def test_anchor_flips_within_noise_not_flagged(self):
        with tempfile.TemporaryDirectory() as tmp:
            base, _ = self._baseline(tmp)  # noise anchor = 10% disagreement
            # 9 anchors flip one round each: 9/100 anchors (9/200 votes = 4.5%)
            # sits below the 10% anchor and the 5% single-vote noise -> OK
            verdicts = (("PASS", "PASS"),) * 91
            verdicts += (("UNKNOWN", "PASS"),) * 9
            make_workspace(tmp, name="out5", verdicts=verdicts, prompt="aa")
            gp5 = make_gp(tmp, name="out5")
            report = jd.compare(base, gp5, tmp)
            self.assertEqual(
                row_of(report, "anchor_flip_rate_vs_noise_anchor")["status"], "OK")
            self.assertEqual(
                row_of(report, "anchor_flip_rate_per_vote_vs_single_vote_noise")["status"],
                "OK")

    def test_config_change_is_confound_not_drift(self):
        with tempfile.TemporaryDirectory() as tmp:
            base, _ = self._baseline(tmp)
            # every anchor flips BUT the prompt changed -> confounded, not drift
            verdicts = (("UNKNOWN", "UNKNOWN"),) * 100
            make_workspace(tmp, name="out4", verdicts=verdicts, prompt="bb")
            gp4 = make_gp(tmp, name="out4")
            report = jd.compare(base, gp4, tmp)
            # confounds are anchor-level now: one entry per anchor
            self.assertEqual(len(report["confounded_anchors"]), 100)
            flip_row = row_of(report, "anchor_flip_rate_vs_noise_anchor")
            self.assertEqual(flip_row["flips"], 0)
            self.assertEqual(flip_row["confounded_anchors"], 100)

    # ---------------- fix 1: noise-anchor null realignment (R14-06) ---------

    def test_noise_doubling_now_detectable(self):
        with tempfile.TemporaryDirectory() as tmp:
            # baseline: noise anchor 10% (two-vote), single-vote p_hat = 5%.
            # new wave: 19/200 = 9.5% of votes flip (below the two-vote
            # anchor, ~1.9x the single-vote noise). The old misaligned null
            # (per-vote statistic vs two-vote anchor) was blind to exactly
            # this; the aligned nulls must flag it.
            verdicts = (("PASS", "PASS"),) * 90 + (("PASS", "UNKNOWN"),) * 10
            make_workspace(tmp, verdicts=verdicts, prompt="aa")
            gp = make_gp(tmp)
            base = baseline_with_anchors(gp, tmp)
            self.assertEqual(base["noise_anchor"]["disagreement_rate"], 0.1)
            self.assertEqual(base["noise_anchor"]["single_vote_noise_rate"], 0.05)
            wave = (("PASS", "PASS"),) * 19 + (("UNKNOWN", "PASS"),) * 19 + \
                   (("PASS", "PASS"),) * 62
            make_workspace(tmp, name="wave", verdicts=wave, prompt="aa")
            report = jd.compare(base, make_gp(tmp, name="wave"), tmp)
            # document the old blind spot: same counts under the old null
            self.assertGreater(jd.binomial_tail_ge(19, 200, 0.10), 0.05)
            self.assertIn(
                row_of(report, "anchor_flip_rate_vs_noise_anchor")["status"],
                ("WARN", "DRIFT"))
            self.assertIn(
                row_of(report, "anchor_flip_rate_per_vote_vs_single_vote_noise")["status"],
                ("WARN", "DRIFT"))
            self.assertIn(report["worst_status"], ("WARN", "DRIFT"))

    # ---------------- fix 2: task stratification (R14-08) -------------------

    def _two_task_baseline(self, tmp):
        # TA: 80% PASS votes; TB: 20% PASS votes; pooled 50%, 200 pairs total
        make_workspace(tmp, name="outA", task="TA", parent="CA",
                       verdicts=(("PASS", "PASS"),) * 80 + (("FAIL", "FAIL"),) * 20)
        make_workspace(tmp, name="outB", task="TB", parent="CB",
                       verdicts=(("PASS", "PASS"),) * 20 + (("FAIL", "FAIL"),) * 80)
        gp = make_multi_gp(tmp, [("outA", "TA", "CA", "judge-a"),
                                 ("outB", "TB", "CB", "judge-a")])
        return baseline_with_anchors(gp, tmp)

    def test_task_mix_change_is_not_false_drift(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = self._two_task_baseline(tmp)
            # new wave judges ONLY task TA, same judges, same within-task rate
            make_workspace(tmp, name="waveA", task="TA", parent="CA",
                           verdicts=(("PASS", "PASS"),) * 80 + (("FAIL", "FAIL"),) * 20)
            report = jd.compare(base, make_gp(tmp, name="waveA", task="TA", parent="CA"),
                                tmp)
            # the pooled row still shows the task-mix shift (as reference)...
            pooled = row_of(report, "vote_pass_rate")
            self.assertEqual(pooled["decision"], False)
            self.assertLess(pooled["z_p_value"], 0.01)  # would have been DRIFT
            # ...but the stratified decision rows and the whole report stay OK
            self.assertEqual(
                row_of(report, "vote_pass_rate_stratified_by_task")["status"], "OK")
            self.assertEqual(report["worst_status"], "OK")
            comp = row_of(report, "task_composition_change")
            self.assertEqual(comp["status"], "NOTE")
            self.assertEqual(comp["baseline_only_tasks"], ["TB"])

    def test_within_task_drift_detected_with_stratification(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = self._two_task_baseline(tmp)
            # both tasks present, TA drops 80% -> 60% within task
            make_workspace(tmp, name="waveA2", task="TA", parent="CA",
                           verdicts=(("PASS", "PASS"),) * 60 + (("FAIL", "FAIL"),) * 40)
            make_workspace(tmp, name="waveB2", task="TB", parent="CB",
                           verdicts=(("PASS", "PASS"),) * 20 + (("FAIL", "FAIL"),) * 80)
            gp = make_multi_gp(tmp, [("waveA2", "TA", "CA", "judge-a"),
                                     ("waveB2", "TB", "CB", "judge-a")],
                               filename="gp-wave2.json")
            report = jd.compare(base, gp, tmp)
            strat = row_of(report, "vote_pass_rate_stratified_by_task")
            self.assertEqual(strat["status"], "DRIFT")
            self.assertEqual(strat["common_tasks_with_votes"], 2)
            self.assertEqual(report["worst_status"], "DRIFT")

    # ---------------- fix 3: anchor-level independence (R14-07) -------------

    def test_correlated_double_flip_counts_one_anchor(self):
        with tempfile.TemporaryDirectory() as tmp:
            base, _ = self._baseline(tmp)  # 100 anchors, noise anchor 10%
            # 10 anchors flip BOTH rounds together (correlated drift): the
            # old code counted 20 independent trials out of 200 and could
            # neither size the cluster nor align the null; the anchor-level
            # test counts 10/100 anchors vs the 10% two-vote anchor
            verdicts = (("PASS", "PASS"),) * 90 + (("UNKNOWN", "UNKNOWN"),) * 10
            make_workspace(tmp, name="out6", verdicts=verdicts, prompt="aa")
            report = jd.compare(base, make_gp(tmp, name="out6"), tmp)
            flip_row = row_of(report, "anchor_flip_rate_vs_noise_anchor")
            self.assertEqual(flip_row["flips"], 10)
            self.assertEqual(flip_row["matched_anchors"], 100)
            vote_row = row_of(report, "anchor_flip_rate_per_vote_vs_single_vote_noise")
            self.assertEqual(vote_row["flips"], 20)
            self.assertEqual(vote_row["matched_votes"], 200)

    # ---------------- fix 4: confound fields (R14-08 / r12-106-4) -----------

    def test_endpoint_and_reasoning_changes_are_confound_reasons(self):
        with tempfile.TemporaryDirectory() as tmp:
            base, _ = self._baseline(tmp)  # endpoint ep1, effort high
            verdicts = (("UNKNOWN", "UNKNOWN"),) * 100
            make_workspace(tmp, name="epwave", verdicts=verdicts, prompt="aa",
                           endpoint="ep2")
            report = jd.compare(base, make_gp(tmp, name="epwave"), tmp)
            reasons = {e["confounded"] for e in report["confounded_anchors"]}
            self.assertEqual(reasons, {"endpoint_sha256 changed (ep1 -> ep2)"})
            make_workspace(tmp, name="efwave", verdicts=verdicts, prompt="aa",
                           effort="low")
            report2 = jd.compare(base, make_gp(tmp, name="efwave"), tmp)
            reasons2 = {e["confounded"] for e in report2["confounded_anchors"]}
            self.assertEqual(reasons2, {"reasoning_effort changed (high -> low)"})

    def test_not_collected_fields_do_not_confound(self):
        with tempfile.TemporaryDirectory() as tmp:
            base, _ = self._baseline(tmp)
            # evaluator_code_sha256 is not_collected on both sides: it must be
            # skipped in comparison, not treated as a mismatch
            verdicts = (("UNKNOWN", "UNKNOWN"),) * 30
            make_workspace(tmp, name="ncwave", verdicts=verdicts, prompt="aa")
            report = jd.compare(base, make_gp(tmp, name="ncwave"), tmp)
            self.assertEqual(len(report["confounded_anchors"]), 0)
            flip_row = row_of(report, "anchor_flip_rate_vs_noise_anchor")
            self.assertEqual(flip_row["flips"], 30)


class CliSelfCheckTests(unittest.TestCase):
    def test_self_check_exit_zero(self):
        self.assertEqual(jd.main(["self-check"]), 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)

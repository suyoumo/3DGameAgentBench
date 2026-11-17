"""judge_drift 单元测试（合成数据，零网络零API零凭据）。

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
                   prompt="aa", started="2026-11-01T00:00:00+00:00"):
    """Write a synthetic parent with the given (r1, r2) verdict pairs."""
    root = Path(tmp)
    slots_dir = root / name / "T1" / "C1" / "att" / "slots"
    slots_dir.mkdir(parents=True, exist_ok=True)
    for idx, (v1, v2) in enumerate(verdicts, start=1):
        for rnd, verdict in ((1, v1), (2, v2)):
            (slots_dir / ("%04d-r%d.json" % (idx, rnd))).write_text(json.dumps({
                "atom_id": "T1.x.C1.a%02d" % idx, "case_id": "case-1",
                "scenario_id": "s%d" % idx, "repeat": rnd, "verdict": verdict,
                "judgment_completed": True,
                "process": "judgment-%04d-r%d-a1-process.json" % (idx, rnd),
            }), encoding="utf-8")
            inv_dir = (root / name / "T1" / "C1" / "att" / "invocations"
                       / ("u%d-%d" % (idx, rnd)))
            inv_dir.mkdir(parents=True, exist_ok=True)
            (inv_dir / "process.json").write_text(json.dumps({
                "name": "judgment-%04d-r%d-a1" % (idx, rnd), "model": model,
                "actual_model": model, "started_at": started,
                "prompt_sha256": prompt}), encoding="utf-8")
    return root / name


def make_gp(tmp, name="out1", judge="judge-a"):
    root = Path(tmp)
    gp = root / ("gp-%s.json" % name)
    gp.write_text(json.dumps({"parent_records": [{
        "status": "COMPLETED", "output": str(root / name), "task": "T1",
        "parent_id": "C1", "selected_attempt": "att", "judge": judge,
    }]}), encoding="utf-8")
    return gp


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
                jd.collect_pairs(json.load(open(gp))["parent_records"], tmp)[0])), 10)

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
        base = jd.build_baseline(gp, tmp)
        base["anchors"] = jd.anchor_table(
            jd.collect_pairs(json.load(open(gp))["parent_records"], tmp)[0])
        return base, gp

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
            drift_rows = [r for r in report["metrics"] if r["status"] == "DRIFT"]
            self.assertTrue(drift_rows, report["metrics"])
            self.assertEqual(report["worst_status"], "DRIFT")

    def test_anchor_flips_flagged_when_above_noise(self):
        with tempfile.TemporaryDirectory() as tmp:
            base, _ = self._baseline(tmp)  # noise anchor = 10% disagreement
            # 60 PP anchors stay, 40 anchors flip both rounds to UNKNOWN:
            # 80/200 = 40% flips >> 10% noise -> must flag
            verdicts = (("PASS", "PASS"),) * 60 + (("UNKNOWN", "UNKNOWN"),) * 40
            make_workspace(tmp, name="out3", verdicts=verdicts, prompt="aa")
            gp3 = make_gp(tmp, name="out3")
            report = jd.compare(base, gp3, tmp)
            flip_row = next(r for r in report["metrics"]
                            if r["metric"] == "anchor_flip_rate_vs_noise_anchor")
            self.assertEqual(flip_row["flips"], 80)  # both rounds of 40 anchors
            self.assertIn(flip_row["status"], ("WARN", "DRIFT"))
            self.assertEqual(len(report["anchor_flips"]), 80)

    def test_anchor_flips_within_noise_not_flagged(self):
        with tempfile.TemporaryDirectory() as tmp:
            base, _ = self._baseline(tmp)  # noise anchor = 10% disagreement
            # 9 anchors flip one round each: 9/200 = 4.5% < 10% noise -> OK
            verdicts = (("PASS", "PASS"),) * 91
            verdicts += (("UNKNOWN", "PASS"),) * 9
            make_workspace(tmp, name="out5", verdicts=verdicts, prompt="aa")
            gp5 = make_gp(tmp, name="out5")
            report = jd.compare(base, gp5, tmp)
            flip_row = next(r for r in report["metrics"]
                            if r["metric"] == "anchor_flip_rate_vs_noise_anchor")
            self.assertEqual(flip_row["status"], "OK")

    def test_config_change_is_confound_not_drift(self):
        with tempfile.TemporaryDirectory() as tmp:
            base, _ = self._baseline(tmp)
            # every anchor flips BUT the prompt changed -> confounded, not drift
            verdicts = (("UNKNOWN", "UNKNOWN"),) * 100
            make_workspace(tmp, name="out4", verdicts=verdicts, prompt="bb")
            gp4 = make_gp(tmp, name="out4")
            report = jd.compare(base, gp4, tmp)
            self.assertEqual(len(report["confounded_anchors"]), 200)
            flip_row = next(r for r in report["metrics"]
                            if r["metric"] == "anchor_flip_rate_vs_noise_anchor")
            self.assertEqual(flip_row["flips"], 0)


class CliSelfCheckTests(unittest.TestCase):
    def test_self_check_exit_zero(self):
        self.assertEqual(jd.main(["self-check"]), 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)

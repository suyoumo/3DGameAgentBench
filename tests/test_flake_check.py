"""Unit tests for probe_longhorizon/flake_check.py 的纯逻辑（analyze_rounds，不碰浏览器）。

抖动口径：只看 pass/fail 二值结论的翻转（仅 PASS 记过，FAIL/UNVERIFIED 都算没过），
sampled_value 等数值的合法波动不算抖动。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from probe_longhorizon.flake_check import analyze_rounds


def row(aid, verdict, **kw):
    return {"assertion_id": aid, "verdict": verdict, **kw}


class TestAnalyzeRounds:
    def test_stable_pass_not_flaky(self):
        rounds = [[row("a", "PASS")] for _ in range(3)]
        r = analyze_rounds(rounds)
        assert r["flaky_count"] == 0
        a = r["assertions"][0]
        assert a["flaky"] is False
        assert a["passes"] == 3
        assert a["verdicts"] == ["PASS", "PASS", "PASS"]

    def test_stable_fail_not_flaky(self):
        # 稳定 FAIL 是 golden_replay 回放的事（oracle 过不了），不是抖动
        rounds = [[row("a", "FAIL")] for _ in range(4)]
        r = analyze_rounds(rounds)
        assert r["flaky_count"] == 0
        a = r["assertions"][0]
        assert a["flaky"] is False
        assert a["passes"] == 0

    def test_outcome_flip_is_flaky(self):
        rounds = [[row("a", "PASS")], [row("a", "FAIL")], [row("a", "PASS")]]
        r = analyze_rounds(rounds)
        assert r["flaky_count"] == 1
        a = r["assertions"][0]
        assert a["flaky"] is True
        assert a["passes"] == 2

    def test_pass_unverified_flip_is_flaky(self):
        # PASS↔UNVERIFIED 也是结论翻转（fps_too_low / runner_error 这类环境抖动同样冤判）
        rounds = [[row("a", "PASS")], [row("a", "UNVERIFIED")]]
        assert analyze_rounds(rounds)["flaky_count"] == 1

    def test_fail_unverified_without_pass_not_flaky(self):
        # 二值口径下两者都是"没过"，互翻不构成 pass/fail 翻转
        rounds = [[row("a", "FAIL")], [row("a", "UNVERIFIED")]]
        assert analyze_rounds(rounds)["flaky_count"] == 0

    def test_numeric_value_variance_not_flaky(self):
        # delta 采样数值合法波动（8.2/7.6/9.0），但 verdict 稳定 PASS → 不算抖动
        rounds = [
            [row("speed", "PASS", sampled_value=(3.0, 8.2))],
            [row("speed", "PASS", sampled_value=(3.0, 7.6))],
            [row("speed", "PASS", sampled_value=(3.1, 9.0))],
        ]
        r = analyze_rounds(rounds)
        assert r["flaky_count"] == 0
        assert r["assertions"][0]["flaky"] is False
        assert r["assertions"][0]["passes"] == 3

    def test_multiple_assertions_mixed(self):
        rounds = [
            [row("a", "PASS"), row("b", "PASS")],
            [row("a", "PASS"), row("b", "FAIL")],
        ]
        r = analyze_rounds(rounds)
        assert r["det_assertion_count"] == 2
        assert r["flaky_count"] == 1
        by_id = {a["assertion_id"]: a for a in r["assertions"]}
        assert by_id["a"]["flaky"] is False
        assert by_id["b"]["flaky"] is True

    def test_kind_and_criterion_id_carried_through(self):
        # golden_replay._run_set 并入的 kind/criterion_id 透传到报告便于定位
        rounds = [[{"kind": "criterion", "criterion_id": "c1",
                    "assertion_id": "a", "verdict": "PASS"}]]
        a = analyze_rounds(rounds)["assertions"][0]
        assert a["kind"] == "criterion"
        assert a["criterion_id"] == "c1"

    def test_single_round_never_flaky(self):
        # 单轮无从翻转（check() 侧会拦 rounds<2，这里锁纯函数口径）
        assert analyze_rounds([[row("a", "PASS")]])["flaky_count"] == 0

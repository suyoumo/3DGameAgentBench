"""test_p6_3_dns_ttl_invalidate — P6-3 回归测试（两处修复的零回归证明）。

修复①（TTL 自适应）：dns_preflight 成功缓存的有效 TTL =
``max(cache_ttl_seconds, TTL_BUILD_DURATION_MULTIPLIER × 上次成功 build 时长)``
（v8a：固定 30s < build 中位间隔 178s，稳态命中率≈0%）；build_guard 在每个
成功 build 后回喂 ``preflight.note_build_success``；节奏随窗口状态落盘。

修复②（选择性作废）：build_guard 仅在 **DNS 相关失败**
（``dns_preflight.is_dns_failure``：gaierror / curl(6) 形态文本）时作废成功
缓存；budget 拒绝（BuildBudgetBlocked）、prescreen 门禁拒绝、普通超时/连接层
失败不再作废（v8a：这些失败占主体，30s TTL 被实际废掉）。

全部离线：合成 probe（synthetic_transport）+ 假时钟，零网络、零凭据。运行：

    python3 -m unittest test_p6_3_dns_ttl_invalidate -v
"""
from __future__ import annotations

import asyncio
import socket
import sys
import tempfile
import unittest
from pathlib import Path

BUILD_GUARD_DIR = (Path(__file__).resolve().parent.parent
                   / "optimization-build-guard-v1")
sys.path.insert(0, str(BUILD_GUARD_DIR))

import build_guard  # noqa: E402
from build_guard import (  # noqa: E402
    BuildBudgetBlocked,
    wrap_invoke_with_build_guard,
)
from build_budget import BuildBudgetConfig, BuildBudgetManager  # noqa: E402
from dns_preflight import (  # noqa: E402
    EndpointPreflight,
    FakeClock,
    PreflightConfig,
    TTL_BUILD_DURATION_MULTIPLIER,
    is_dns_failure,
)
from synthetic_transport import (  # noqa: E402
    CURL6_DETAIL,
    BuildOutcome,
    BuildTransportFailure,
    SleepRecorder,
    ScriptedProbe,
    SyntheticBuildInvoke,
    always_ok_probe,
    ok_outcome,
)

CFG = {"provider": "provider-alpha", "base_url": "https://alpha.example/api"}
WORK = "/tmp-output/run-x/task-aa/parent-01"      # 末两段 -> parent 身份


def make_engine(probe, *, config=None, state_dir=None):
    clock = FakeClock()
    sleep = SleepRecorder(clock)
    engine = EndpointPreflight(probe_fn=probe, config=config, clock=clock,
                               sleep_fn=sleep, state_dir=state_dir)
    return engine, clock


def run(coro):
    return asyncio.run(coro)


class PrescreenRejected(Exception):
    """合成 prescreen 门禁拒绝（optimization-builder-contract-v1 形态替身）。"""


# ============================================================ 修复①：TTL 自适应
class AdaptiveTTLTests(unittest.TestCase):
    def test_ttl_defaults_to_floor_without_build_history(self):
        engine, clock = make_engine(always_ok_probe())
        self.assertEqual(engine.effective_cache_ttl(CFG), 30.0)  # 无历史=下限
        self.assertEqual(TTL_BUILD_DURATION_MULTIPLIER, 2.0)     # 规约倍数

        async def main():
            first = await engine.check_endpoint(CFG)
            clock.advance(29.9)
            warm = await engine.check_endpoint(CFG)
            clock.advance(0.2)
            fresh = await engine.check_endpoint(CFG)
            return first, warm, fresh

        first, warm, fresh = run(main())
        self.assertEqual((first.source, warm.source, fresh.source),
                         ("probe", "cache", "probe"))  # 原固定 TTL 行为保留

    def test_ttl_adapts_to_two_x_last_successful_build(self):
        probe = always_ok_probe()
        engine, clock = make_engine(probe)

        async def main():
            await engine.check_endpoint(CFG)              # t=0 现探+缓存
            ttl = engine.note_build_success(CFG, 100.0)   # 成功 build 100s
            clock.advance(150.0)                          # 远过 30s 固定 TTL
            warm = await engine.check_endpoint(CFG)       # 仍在 2×100s 内：命中
            count_warm = probe.call_count
            clock.advance(51.0)                           # 累计 201s > 200s
            fresh = await engine.check_endpoint(CFG)      # 过期重探
            return ttl, warm, count_warm, fresh

        ttl, warm, count_warm, fresh = run(main())
        self.assertEqual(ttl, 200.0)                      # max(30, 2×100)
        self.assertEqual(warm.source, "cache")            # 稳态命中率恢复
        self.assertEqual(count_warm, 1)
        self.assertEqual(fresh.source, "probe")
        self.assertEqual(probe.call_count, 2)

    def test_ttl_floor_never_lowered_by_short_build(self):
        engine, clock = make_engine(always_ok_probe())
        self.assertEqual(engine.note_build_success(CFG, 5.0), 30.0)  # max(30,10)
        engine2, _ = make_engine(
            always_ok_probe(), config=PreflightConfig(cache_ttl_seconds=60.0))
        self.assertEqual(engine2.note_build_success(CFG, 5.0), 60.0)

        async def main():
            await engine.check_endpoint(CFG)
            clock.advance(29.0)
            warm = await engine.check_endpoint(CFG)
            clock.advance(2.0)
            fresh = await engine.check_endpoint(CFG)
            return warm, fresh

        warm, fresh = run(main())
        self.assertEqual((warm.source, fresh.source), ("cache", "probe"))

    def test_nonpositive_duration_ignored(self):
        engine, _ = make_engine(always_ok_probe())
        self.assertEqual(engine.note_build_success(CFG, 0.0), 30.0)
        self.assertEqual(engine.note_build_success(CFG, -3.0), 30.0)
        self.assertEqual(engine.effective_cache_ttl(CFG), 30.0)

    def test_build_rhythm_persists_across_instances(self):
        with tempfile.TemporaryDirectory() as tmp:
            engine, _ = make_engine(always_ok_probe(), state_dir=tmp)
            engine.note_build_success(CFG, 120.0)
            reloaded, _ = make_engine(always_ok_probe(), state_dir=tmp)
            # 缓存不跨进程，但批次节奏（自适应 TTL 依据）跨进程保留
            self.assertEqual(reloaded.effective_cache_ttl(CFG), 240.0)

    def test_build_guard_success_feeds_preflight_ttl(self):
        engine, clock = make_engine(always_ok_probe())
        budget = BuildBudgetManager()

        async def invoke(work, prompt, name, harness, timeout, **kwargs):
            clock.advance(120.0)                          # 成功 build 实际耗时
            return {"approved": True}

        wrapper = wrap_invoke_with_build_guard(
            invoke, preflight=engine, budget=budget,
            provider_config=CFG, clock=clock)

        async def main():
            await wrapper(WORK, "p", "build-1", "h", 600)
            ttl = engine.effective_cache_ttl(CFG)
            clock.advance(200.0)                          # > 30s 固定 TTL
            warm = await wrapper(WORK, "p", "build-2", "h", 600)
            return ttl, warm

        ttl, warm = run(main())
        self.assertEqual(ttl, 240.0)                      # max(30, 2×120)
        self.assertTrue(warm["approved"])                 # 240s 内零探测成本


# ==================================================== 修复②：选择性作废缓存
class IsDnsFailureTests(unittest.TestCase):
    def test_dns_shapes_are_detected(self):
        self.assertTrue(is_dns_failure(socket.gaierror("nodename nor servname")))
        self.assertTrue(is_dns_failure(
            BuildTransportFailure("dns", CURL6_DETAIL)))          # curl(6)
        self.assertTrue(is_dns_failure(RuntimeError(
            "getaddrinfo ENOTFOUND api.minimax.cn")))
        chained = RuntimeError("transport failed")
        chained.__cause__ = socket.gaierror("[Errno -2] Name or service not known")
        self.assertTrue(is_dns_failure(chained))                  # cause 链穿透

    def test_non_dns_failures_are_not_detected(self):
        self.assertFalse(is_dns_failure(
            BuildTransportFailure("timeout", "65536-token build timed out at "
                                             "600s in a slow service window")))
        self.assertFalse(is_dns_failure(RuntimeError(
            "build budget blocked for task-aa/parent-01: attempt 4 > cap 3")))
        self.assertFalse(is_dns_failure(PrescreenRejected(
            "prescreen gate: review-1 static precheck failed")))
        self.assertFalse(is_dns_failure(ValueError("invalid payload")))
        self.assertFalse(is_dns_failure(None))


class SelectiveInvalidationTests(unittest.TestCase):
    def _wrapper(self, engine, clock, transport, *, budget=None, gate=None):
        return wrap_invoke_with_build_guard(
            transport, preflight=engine, budget=budget,
            provider_config=CFG, clock=clock, gate_wrapper=gate)

    def test_dns_failure_still_invalidates_cache(self):
        # 门卫不能被修坏：DNS 失败仍要作废（缓存结论确实可疑）
        engine, clock = make_engine(always_ok_probe())
        transport = SyntheticBuildInvoke(
            [BuildOutcome("success"), BuildOutcome("dns_fail")])
        wrapper = self._wrapper(engine, clock, transport)

        async def main():
            await wrapper(WORK, "p", "build-1", "h", 600)     # 成功，缓存暖
            try:
                await wrapper(WORK, "p", "build-2", "h", 600)  # 0s DNS 失败
            except BuildTransportFailure:
                pass
            return await engine.check_endpoint(CFG)

        result = run(main())
        self.assertEqual(result.source, "probe")              # 已作废 -> 重探

    def test_budget_block_does_not_invalidate_cache(self):
        # v8a 发现的 build_guard.py:292-298 缺陷主体：budget 拒绝从未触达端点
        engine, clock = make_engine(always_ok_probe())
        budget = BuildBudgetManager(
            config=BuildBudgetConfig(max_builds_per_parent=1))
        transport = SyntheticBuildInvoke([BuildOutcome("success"),
                                          BuildOutcome("success")])
        wrapper = self._wrapper(engine, clock, transport, budget=budget)

        async def main():
            await wrapper(WORK, "p", "build-1", "h", 600)     # 第 1 个：放行
            try:
                await wrapper(WORK, "p", "build-2", "h", 600)  # 第 2 个：拒绝
            except BuildBudgetBlocked:
                pass
            return await engine.check_endpoint(CFG)

        result = run(main())
        self.assertEqual(result.source, "cache")              # 缓存未被作废
        self.assertEqual(engine.provider_paused(CFG), False)

    def test_prescreen_rejection_does_not_invalidate_cache(self):
        engine, clock = make_engine(always_ok_probe())

        def gate(inner):
            async def gated(work, prompt, name, harness, timeout, **kwargs):
                raise PrescreenRejected("review-1 static precheck failed")
            return gated

        transport = SyntheticBuildInvoke([BuildOutcome("success")])
        wrapper = self._wrapper(engine, clock, transport, gate=gate)

        async def main():
            await engine.check_endpoint(CFG)                  # 先暖缓存（现探）
            try:
                await wrapper(WORK, "p", "build-1", "h", 600)  # 门禁拒绝
            except PrescreenRejected:
                pass
            return await engine.check_endpoint(CFG)

        result = run(main())
        self.assertEqual(result.source, "cache")              # 拒绝不作废缓存

    def test_non_dns_transport_failure_does_not_invalidate_cache(self):
        engine, clock = make_engine(always_ok_probe())
        transport = SyntheticBuildInvoke(
            [BuildOutcome("success"), BuildOutcome("slow_window_timeout")])
        wrapper = self._wrapper(engine, clock, transport)

        async def main():
            await wrapper(WORK, "p", "build-1", "h", 600)
            try:
                await wrapper(WORK, "p", "build-2", "h", 600)  # 600s 慢窗超时
            except BuildTransportFailure:
                pass
            return await engine.check_endpoint(CFG)

        result = run(main())
        self.assertEqual(result.source, "cache")              # 非 DNS 不作废


if __name__ == "__main__":
    unittest.main()

"""test_dns_preflight — DNS/端点预检测试（可达 / 不可达 / 退避 / 缓存过期）。

全部离线：合成 probe_fn + FakeClock + SleepRecorder（见 synthetic_transport.py），
零网络、零凭据、无任何题目硬编码。运行：

    python3 -m unittest test_dns_preflight -v     # 或 pytest test_dns_preflight.py
"""
from __future__ import annotations

import asyncio
import json
import os
import tempfile
import unittest

from dns_preflight import (
    EndpointPreflight,
    FakeClock,
    PreflightConfig,
    ProbeOutcome,
    check_endpoint as module_check_endpoint,
    classify_exception,
)
from synthetic_transport import (
    CURL6_DETAIL,
    SleepRecorder,
    ScriptedProbe,
    always_ok_probe,
    connect_outcome,
    dns_outcome,
    dns_window_probe,
    http_500_outcome,
    ok_outcome,
    timeout_outcome,
    transient_dns_probe,
)

CFG = {"provider": "provider-alpha", "base_url": "https://alpha.example/api"}


def make_engine(probe, *, config=None, state_dir=None):
    clock = FakeClock()
    sleep = SleepRecorder(clock)
    engine = EndpointPreflight(probe_fn=probe, config=config, clock=clock,
                               sleep_fn=sleep, state_dir=state_dir)
    return engine, clock, sleep


class ReachableTests(unittest.TestCase):
    def test_first_probe_ok_proceeds_and_caches(self):
        probe = always_ok_probe()
        engine, clock, sleep = make_engine(probe)

        async def main():
            first = await engine.check_endpoint(CFG)
            second = await engine.check_endpoint(CFG)  # 30s 内：缓存复用
            return first, second

        first, second = asyncio.run(main())
        self.assertTrue(first.ok)
        self.assertEqual(first.decision, "proceed")
        self.assertEqual(first.source, "probe")
        self.assertEqual(len(first.attempts), 1)
        self.assertEqual(first.attempts[0]["kind"], "ok")
        self.assertEqual(probe.call_count, 1)          # 只探了一次
        self.assertEqual(sleep.requests, [])           # 成功不退避
        self.assertEqual(second.decision, "proceed")
        self.assertEqual(second.source, "cache")
        self.assertEqual(probe.call_count, 1)          # 缓存命中，无新探测
        self.assertEqual(second.window["state"], "open")
        self.assertFalse(engine.provider_paused(CFG))
        self.assertEqual(engine.paused_providers(), [])

    def test_cache_expires_after_ttl(self):
        probe = ScriptedProbe([ok_outcome(), ok_outcome()])
        engine, clock, sleep = make_engine(probe)

        async def main():
            first = await engine.check_endpoint(CFG)
            clock.advance(29.9)
            warm = await engine.check_endpoint(CFG)     # 仍在 30s 内
            count_after_warm = probe.call_count
            clock.advance(0.2)                           # 累计 30.1s -> 过期
            fresh = await engine.check_endpoint(CFG)
            return first, warm, fresh, count_after_warm

        first, warm, fresh, count_after_warm = asyncio.run(main())
        self.assertEqual(first.source, "probe")
        self.assertEqual(warm.source, "cache")
        self.assertEqual(count_after_warm, 1)            # 缓存期内零新探测
        self.assertEqual(fresh.source, "probe")          # 过期后重探
        self.assertEqual(probe.call_count, 2)
        self.assertEqual(fresh.decision, "proceed")

    def test_http_4xx_counts_as_reachable(self):
        # 401/403/404/405 同样证明 DNS+TCP+TLS+HTTP 全通（不带凭据的 HEAD）
        probe = ScriptedProbe([ok_outcome(status=405)])
        engine, _, _ = make_engine(probe)

        async def main():
            return await engine.check_endpoint(CFG)

        result = asyncio.run(main())
        self.assertEqual(result.decision, "proceed")
        self.assertTrue(result.ok)

    def test_http_5xx_is_failure_but_recoverable(self):
        probe = ScriptedProbe([http_500_outcome(), ok_outcome()])
        engine, clock, sleep = make_engine(probe)

        async def main():
            return await engine.check_endpoint(CFG)

        result = asyncio.run(main())
        # 5xx -> 失败#1 -> 退避 5s -> 重探成功
        self.assertEqual(result.decision, "proceed")
        self.assertEqual(len(result.attempts), 2)
        self.assertEqual(sleep.requests, [5.0])
        self.assertTrue(result.ok)


class UnreachableTests(unittest.TestCase):
    def test_three_consecutive_dns_failures_close_window(self):
        probe = dns_window_probe()
        engine, clock, sleep = make_engine(probe)

        async def main():
            return await engine.check_endpoint(CFG)

        result = asyncio.run(main())
        self.assertEqual(result.decision, "dns_window_closed")
        self.assertFalse(result.ok)
        self.assertTrue(result.provider_paused)
        self.assertEqual(result.consecutive_failures, 3)
        self.assertEqual(len(result.attempts), 3)
        for attempt in result.attempts:
            self.assertEqual(attempt["kind"], "dns")
            self.assertEqual(attempt["latency_seconds"], 0.0)  # 0 秒即失败
        # 退避序列：失败#1 后 5s、失败#2 后 15s；失败#3 关窗
        self.assertEqual(sleep.requests, [5.0, 15.0])
        self.assertEqual(engine.paused_providers(),
                         ["provider-alpha|https://alpha.example/api"])

    def test_closed_window_refuses_without_probing(self):
        probe = dns_window_probe()          # 3 失败耗尽后重复最后一个（dns）
        engine, clock, sleep = make_engine(probe)

        async def main():
            closed = await engine.check_endpoint(CFG)
            clock.advance(10.0)             # 关窗 10s 后（< 45s 重探点）
            refusal = await engine.check_endpoint(CFG)
            return closed, refusal

        closed, refusal = asyncio.run(main())
        self.assertEqual(closed.decision, "dns_window_closed")
        self.assertEqual(refusal.decision, "dns_window_closed")
        self.assertEqual(refusal.source, "window_state")   # 未探测
        self.assertEqual(probe.call_count, 3)              # 没有新探测
        self.assertEqual(sleep.requests, [5.0, 15.0])      # 也没有新退避
        self.assertGreater(refusal.window["seconds_until_recheck"], 0)

    def test_window_reopens_after_recheck_interval_success(self):
        probe = ScriptedProbe([dns_outcome(), dns_outcome(), dns_outcome(),
                               ok_outcome()])
        engine, clock, sleep = make_engine(probe)

        async def main():
            closed = await engine.check_endpoint(CFG)
            clock.advance(45.0)             # 恰到 45s 重探点
            reopened = await engine.check_endpoint(CFG)
            cached = await engine.check_endpoint(CFG)
            return closed, reopened, cached

        closed, reopened, cached = asyncio.run(main())
        self.assertEqual(closed.decision, "dns_window_closed")
        self.assertEqual(reopened.decision, "proceed")
        self.assertTrue(reopened.reopened)
        self.assertEqual(reopened.source, "window_recheck")
        self.assertEqual(cached.source, "cache")          # 重开后正常缓存
        self.assertEqual(engine.paused_providers(), [])

    def test_window_stays_closed_when_recheck_fails(self):
        probe = ScriptedProbe([dns_outcome()] * 5)
        engine, clock, sleep = make_engine(probe)

        async def main():
            closed = await engine.check_endpoint(CFG)     # 3 失败关窗（probe 1-3）
            clock.advance(45.0)
            still = await engine.check_endpoint(CFG)      # 重探失败（probe 4）
            clock.advance(10.0)
            refusal = await engine.check_endpoint(CFG)    # 仍关窗（probe 5 未用）
            return closed, still, refusal

        closed, still, refusal = asyncio.run(main())
        self.assertEqual(still.decision, "dns_window_closed")
        self.assertEqual(still.source, "window_recheck")
        self.assertEqual(still.consecutive_failures, 4)
        self.assertEqual(refusal.source, "window_state")
        self.assertEqual(probe.call_count, 4)             # 第 5 个结局没被消费

    def test_transient_dns_recovers_within_check(self):
        probe = transient_dns_probe(failures=2)           # 失败,失败,成功
        engine, clock, sleep = make_engine(probe)

        async def main():
            return await engine.check_endpoint(CFG)

        result = asyncio.run(main())
        self.assertEqual(result.decision, "proceed")      # 自愈，不关窗
        self.assertEqual(len(result.attempts), 3)
        self.assertEqual(sleep.requests, [5.0, 15.0])
        self.assertEqual(engine.paused_providers(), [])


class ConfigAndStateTests(unittest.TestCase):
    def test_config_validation(self):
        with self.assertRaises(ValueError):
            PreflightConfig(backoff_schedule=(5.0,))      # 少于连续失败阈值
        with self.assertRaises(ValueError):
            PreflightConfig(consecutive_failures_to_close=0)
        with self.assertRaises(ValueError):
            PreflightConfig(cache_ttl_seconds=-1)

    def test_provider_config_validation(self):
        engine, _, _ = make_engine(always_ok_probe())

        async def main():
            await engine.check_endpoint({"base_url": "x"})   # 缺 provider

        with self.assertRaises(ValueError):
            asyncio.run(main())

    def test_window_state_persists_across_instances(self):
        with tempfile.TemporaryDirectory() as tmp:
            probe = dns_window_probe()
            engine, _, _ = make_engine(probe, state_dir=tmp)

            async def close():
                return await engine.check_endpoint(CFG)

            asyncio.run(close())
            self.assertTrue(engine.provider_paused(CFG))
            # 崩溃重启：新实例从盘上恢复"窗口关闭"（缓存不跨进程）
            reloaded, _, _ = make_engine(always_ok_probe(), state_dir=tmp)
            self.assertTrue(reloaded.provider_paused(CFG))

            async def refusal():
                return await reloaded.check_endpoint(CFG)

            result = asyncio.run(refusal())
            self.assertEqual(result.decision, "dns_window_closed")
            self.assertEqual(result.source, "window_state")

    def test_operator_reopen(self):
        probe = dns_window_probe()
        engine, clock, sleep = make_engine(probe)

        async def main():
            closed = await engine.check_endpoint(CFG)
            reopened_flag = engine.reopen_provider(CFG)
            after = await engine.check_endpoint(CFG)      # 窗口开了：现探（ok）
            return closed, reopened_flag, after

        closed, reopened_flag, after = asyncio.run(main())
        self.assertEqual(closed.decision, "dns_window_closed")
        self.assertTrue(reopened_flag)
        # probe 脚本耗尽后重复最后一个 dns 失败——所以 after 仍会关窗；
        # 但它必须是"现探"而非窗口拒绝
        self.assertEqual(after.source, "probe")
        engine.reopen_provider(CFG)
        self.assertFalse(engine.provider_paused(CFG))
        self.assertFalse(engine.reopen_provider(CFG))     # 开窗时重开是 no-op

    def test_events_ledger_written(self):
        with tempfile.TemporaryDirectory() as tmp:
            probe = dns_window_probe()
            engine, _, _ = make_engine(probe, state_dir=tmp)

            async def main():
                await engine.check_endpoint(CFG)

            asyncio.run(main())
            path = os.path.join(tmp, "preflight-events.jsonl")
            self.assertTrue(os.path.isfile(path))
            events = [json.loads(line) for line in
                      open(path, encoding="utf-8") if line.strip()]
            kinds = {event["event"] for event in events}
            self.assertIn("dns_window_closed", kinds)
            closed = next(e for e in events
                          if e["event"] == "dns_window_closed")
            self.assertEqual(closed["provider"], "provider-alpha")
            self.assertEqual(len(closed["attempts"]), 3)
            self.assertIn(CURL6_DETAIL, closed["attempts"][0]["detail"])

    def test_invalidate_drops_positive_cache(self):
        probe = ScriptedProbe([ok_outcome(), ok_outcome()])
        engine, clock, sleep = make_engine(probe)

        async def main():
            first = await engine.check_endpoint(CFG)
            invalidated = engine.invalidate(CFG)   # 观察到调用失败 -> 作废缓存
            second = await engine.check_endpoint(CFG)
            return first, invalidated, second

        first, invalidated, second = asyncio.run(main())
        self.assertEqual(first.source, "probe")
        self.assertTrue(invalidated)
        self.assertEqual(second.source, "probe")   # 缓存没了，必须现探
        self.assertEqual(probe.call_count, 2)
        # 缓存已再次填充：作废一次 True，紧接着再作废 False
        self.assertTrue(engine.invalidate(CFG))
        self.assertFalse(engine.invalidate(CFG))

    def test_failure_kinds_share_the_same_path(self):
        # connect / timeout 类失败与 dns 走同一条退避-关窗路径（分类只进证据）
        for outcome_factory in (connect_outcome, timeout_outcome):
            probe = ScriptedProbe([outcome_factory()] * 3)
            engine, clock, sleep = make_engine(probe)

            async def main():
                return await engine.check_endpoint(CFG)

            result = asyncio.run(main())
            self.assertEqual(result.decision, "dns_window_closed")
            self.assertEqual(result.error["kind"], outcome_factory().kind)

    def test_module_level_check_endpoint(self):
        # 接口形状：check_endpoint(provider_config) -> PreflightResult
        async def main():
            return await module_check_endpoint(
                CFG, probe_fn=always_ok_probe(), clock=FakeClock(),
                sleep_fn=SleepRecorder(FakeClock()))

        result = asyncio.run(main())
        self.assertEqual(result.decision, "proceed")
        self.assertEqual(result.provider, "provider-alpha")

    def test_classify_exception(self):
        import socket

        self.assertEqual(classify_exception(socket.gaierror("name fail")), "dns")
        self.assertEqual(classify_exception(TimeoutError()), "timeout")
        self.assertEqual(classify_exception(ConnectionRefusedError()), "connect")
        self.assertEqual(classify_exception(RuntimeError("x")), "unknown")


class CustomPolicyTests(unittest.TestCase):
    def test_custom_backoff_schedule_and_threshold(self):
        config = PreflightConfig(backoff_schedule=(1.0, 2.0, 4.0),
                                 consecutive_failures_to_close=3)
        probe = ScriptedProbe([ProbeOutcome(False, "dns", "x")] * 3)
        engine, clock, sleep = make_engine(probe, config=config)

        async def main():
            closed = await engine.check_endpoint(CFG)
            clock.advance(3.9)                     # < 4s 重探点
            refusal = await engine.check_endpoint(CFG)
            return closed, refusal

        closed, refusal = asyncio.run(main())
        self.assertEqual(closed.decision, "dns_window_closed")
        self.assertEqual(sleep.requests, [1.0, 2.0])
        self.assertEqual(refusal.source, "window_state")
        self.assertAlmostEqual(
            refusal.window["seconds_until_recheck"], 0.1, places=5)

    def test_threshold_one_closes_on_first_failure(self):
        config = PreflightConfig(backoff_schedule=(5.0,),
                                 consecutive_failures_to_close=1,
                                 window_recheck_seconds=7.0)
        probe = ScriptedProbe([dns_outcome()])
        engine, clock, sleep = make_engine(probe, config=config)

        async def main():
            return await engine.check_endpoint(CFG)

        result = asyncio.run(main())
        self.assertEqual(result.decision, "dns_window_closed")
        self.assertEqual(sleep.requests, [])       # 首败即关，无退避
        self.assertEqual(result.window["recheck_at"], clock.now() + 7.0)


if __name__ == "__main__":
    unittest.main()
